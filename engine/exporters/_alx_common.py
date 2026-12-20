"""anyLogistix 3.4.3 Excel 与 SQLite 导出器共享的规范转换逻辑（零案例硬编码）。"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from engine.scenario_loader import CaseBundle

ALX_DATE_FORMAT = "M/d/yy HH:mm:ss"

EVENTS_13_HEADERS = [
    "ID",
    "Name",
    "Event Type",
    "Col 1",
    "Col 2",
    "Col 3",
    "Col 4",
    "Occurrence Type",
    "Occurrence Time",
    "Col 5",
    "Col 6",
    "Trigger",
    "Probability",
]

GATES_10_HEADERS = [
    "ID",
    "Name",
    "Facility",
    "Type",
    "Number of Gates",
    "Units",
    "Processing Time",
    "Col 1",
    "Col 2",
    "Time Unit",
]

DEMAND_DETERMINISTIC_22_HEADERS = [
    "ID",
    "Customer",
    "Product",
    "Demand Type",
    "Col 1",
    "Col 2",
    "Col 3",
    "Col 4",
    "Col 5",
    "Col 6",
    "Col 7",
    "Col 8",
    "Col 9",
    "Col 10",
    "Time Period",
    "Revenue",
    "Currency",
    "Expected Lead Time",
    "Time Unit",
    "Minimum Split Ratio",
    "Backorder Policy",
    "Inclusion Type",
]


def naive_dt(value: Any) -> datetime | None:
    """将日期字符串或 Timestamp 转为无时区 Python datetime。"""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, pd.Timestamp):
        dt = value.to_pydatetime()
    elif isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if not text or text.lower() in {"nan", "none", "nat"}:
            return None
        dt = datetime.fromisoformat(text)
    return dt.replace(tzinfo=None)


def format_alx_dt_str(dt: datetime) -> str:
    """按 anyLogistix 原生 SQLite 口径格式化无前导零日期字符串 ``M/d/yy HH:mm:ss``。"""
    return f"{dt.month}/{dt.day}/{dt.strftime('%y %H:%M:%S')}"


def to_export_ccy(cny_amount: float, bundle: CaseBundle) -> float:
    """按案例汇率将内部 CNY 折算为导出目标币种。"""
    return cny_amount / float(bundle.manifest.cny_per_usd)


def compute_lmo_stop_date(bundle: CaseBundle, horizon_start: datetime, horizon_end: datetime) -> datetime:
    """计算 Last mile optimization 实验终止时间，确保覆盖配置的多日配发窗口。"""
    candidate = horizon_start + timedelta(days=int(bundle.manifest.lmo_window_days))
    return min(candidate, horizon_end)


def select_line_for_product(
    factory_id: str,
    product_family: str,
    lines_df: pd.DataFrame,
    sku_id: str | None = None,
) -> pd.Series | None:
    """严格根据工厂、SKU 白名单或产品族匹配兼容产线；未命中返回 None（禁止兜底）。"""
    if lines_df.empty:
        return None
    fac_lines = lines_df[lines_df["factory_id"].astype(str) == factory_id]
    if fac_lines.empty:
        return None
    for _, lrow in fac_lines.iterrows():
        raw_skus = str(lrow.get("supported_skus", "") if pd.notna(lrow.get("supported_skus")) else "")
        sku_set = {x.strip() for x in raw_skus.split(";") if x.strip()}
        if sku_set:
            if sku_id and sku_id in sku_set:
                return lrow
            continue
        raw_fams = str(lrow.get("supported_families", "") if pd.notna(lrow.get("supported_families")) else "")
        fams = {x.strip() for x in raw_fams.split(";") if x.strip()}
        if fams and product_family in fams:
            return lrow
    return None


def select_manufacturing_edges_for_factory_sku(
    factory_id: str,
    sku_id: str,
    bundle: CaseBundle,
    product_family: str = "",
) -> pd.DataFrame:
    """优先从 ``manufacturing_edges`` 返回工厂×SKU 全部兼容产线边（按 priority_rank 升序）；无资质则返回空表。"""
    mfg_df = getattr(bundle, "manufacturing_edges", pd.DataFrame())
    if mfg_df is not None and not mfg_df.empty:
        matched = mfg_df[
            (mfg_df["factory_id"].astype(str) == factory_id) & (mfg_df["sku_id"].astype(str) == sku_id)
        ]
        if matched.empty:
            return matched
        return matched.sort_values(["priority_rank", "line_id"])

    lines_df = bundle.production_lines
    if lines_df.empty:
        return pd.DataFrame()
    fac_lines = lines_df[lines_df["factory_id"].astype(str) == factory_id]
    rows: list[dict[str, Any]] = []
    for _, lr in fac_lines.iterrows():
        raw_skus = str(lr.get("supported_skus", "") if pd.notna(lr.get("supported_skus")) else "")
        sku_set = {x.strip() for x in raw_skus.split(";") if x.strip()}
        raw_fams = str(lr.get("supported_families", "") if pd.notna(lr.get("supported_families")) else "")
        fams = {x.strip() for x in raw_fams.split(";") if x.strip()}
        if (sku_set and sku_id in sku_set) or (not sku_set and fams and product_family in fams):
            rows.append(
                {
                    "factory_id": factory_id,
                    "line_id": str(lr["line_id"]),
                    "sku_id": sku_id,
                    "bom_id": None,
                    "role": "PRIMARY",
                    "priority_rank": 1,
                    "rate_units_per_hour": float(lr["rate_units_per_hour"]),
                    "processing_cost_cny_per_unit": float(lr["processing_cost_cny_per_unit"]),
                    "yield_rate": 1.0,
                }
            )
    return pd.DataFrame(rows)


def build_sourcing_rows_from_edges(bundle: CaseBundle) -> list[tuple[str, str, str, list[str]]]:
    """将纯图边 ``supply_edges`` 与 ``distribution_edges`` 转为 ALX ``Sourcing`` 行列表。"""
    sup_df = getattr(bundle, "supply_edges", pd.DataFrame())
    dist_df = getattr(bundle, "distribution_edges", pd.DataFrame())
    rows: list[tuple[str, str, str, list[str]]] = []

    if sup_df is not None and not sup_df.empty:
        for (fid, rm), grp in sup_df.sort_values("priority_rank").groupby(["factory_id", "raw_sku_id"], sort=False):
            srcs = list(dict.fromkeys(str(x) for x in grp["supplier_id"].tolist()))
            roles = set(grp["role"].astype(str).tolist())
            stype = "SourcingTypeSingleClosest" if ("SOLE" in roles or len(srcs) == 1) else "SourcingTypeMultipleClosest"
            rows.append((str(fid), str(rm), stype, srcs))

    if dist_df is not None and not dist_df.empty:
        for (did, sku), grp in dist_df.sort_values("priority_rank").groupby(["dest_site_id", "sku_id"], sort=False):
            srcs = list(dict.fromkeys(str(x) for x in grp["origin_site_id"].tolist()))
            pols = set(grp["sourcing_policy"].astype(str).tolist()) if "sourcing_policy" in grp.columns else set()
            roles = set(grp["role"].astype(str).tolist()) if "role" in grp.columns else set()
            if "SINGLE" in pols or "EXCLUSIVE" in roles or len(srcs) == 1:
                stype = "SourcingTypeSingleClosest"
            elif "SPLIT_RATIO" in pols:
                stype = "SourcingTypeSplitByRatio"
            else:
                stype = "SourcingTypeMultipleClosest"
            sku_out = "(All products)" if str(sku) == "*" else str(sku)
            rows.append((str(did), sku_out, stype, srcs))

    if rows:
        return rows

    if not bundle.sourcing_rules.empty:
        for _, r in bundle.sourcing_rules.iterrows():
            srcs = [x.strip() for x in str(r["source_ids"]).split(";") if x.strip()]
            if srcs:
                rows.append((str(r["destination_id"]), str(r["sku_id"]), str(r["sourcing_type"]), srcs))
    return rows


def _normalize_hhmmss(raw: str) -> str:
    text = raw.strip()
    if len(text) == 5 and ":" in text:
        return f"{text}:00"
    if len(text) == 8:
        return text
    return "08:00:00"


def _time_str_to_seconds(t_str: str) -> int:
    parts = [int(p) for p in t_str.split(":")]
    return parts[0] * 3600 + parts[1] * 60 + (parts[2] if len(parts) > 2 else 0)


@dataclass
class AlxGateSpec:
    """规范化装卸月台定义。"""

    gate_id: str
    facility_id: str
    gate_type: str
    num_gates: int
    units: str
    processing_minutes: float
    vehicle_types: list[str]


@dataclass
class AlxTimeWindowSpec:
    """规范化营业时间窗定义。"""

    window_id: str
    facility_id: str
    operation: str
    start_time: str
    end_time: str


def build_gate_specs(bundle: CaseBundle) -> list[AlxGateSpec]:
    """从 ``sites`` 与 ``transport_lanes`` 构造 ALX 月台与车型绑定明细。"""
    sites_df = bundle.sites
    lanes_df = bundle.transport_lanes
    all_vtypes = (
        sorted({str(v) for v in lanes_df["vehicle_type"].dropna().tolist() if str(v).strip()})
        if not lanes_df.empty
        else []
    )

    specs: list[AlxGateSpec] = []
    for _, s in sites_df.iterrows():
        raw_gates = s.get("dock_gates_count")
        if raw_gates is None or (isinstance(raw_gates, float) and math.isnan(raw_gates)):
            continue
        num_gates = int(raw_gates)
        if num_gates <= 0:
            continue

        sid = str(s["site_id"])
        stype = str(s["site_type"])
        # ALX LMO 将月台表站点强转为 IDestinationData，SupplierData 未实现该接口，须跳过供应商
        if stype == "SUPPLIER":
            continue
        if stype == "CUSTOMER":
            gtype = "UnloadingGate"
            units = "pcs"
            proc_min = 0.05
        else:
            gtype = "MultifunctionalGate"
            units = "Vehicle"
            proc_min = 15.0

        site_vts: set[str] = set()
        if not lanes_df.empty:
            mask = (lanes_df["origin_site_id"].astype(str) == sid) | (
                lanes_df["dest_site_id"].astype(str) == sid
            )
            site_vts = {
                str(v) for v in lanes_df.loc[mask, "vehicle_type"].dropna().tolist() if str(v).strip()
            }
        bound_vts = sorted(site_vts) if site_vts else list(all_vtypes)
        if not bound_vts:
            continue

        specs.append(
            AlxGateSpec(
                gate_id=f"Gate_{sid}",
                facility_id=sid,
                gate_type=gtype,
                num_gates=num_gates,
                units=units,
                processing_minutes=proc_min,
                vehicle_types=bound_vts,
            )
        )
    return specs


def build_time_window_specs(bundle: CaseBundle) -> list[AlxTimeWindowSpec]:
    """解析 ``sites.open_hours_json`` 为去重、非重叠的 ALX ``Time Windows``。"""
    specs: list[AlxTimeWindowSpec] = []
    win_idx = 0

    for _, s in bundle.sites.iterrows():
        raw_json = s.get("open_hours_json")
        if raw_json is None or (isinstance(raw_json, float) and math.isnan(raw_json)):
            continue
        text = str(raw_json).strip()
        if not text:
            continue
        try:
            hours_map = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(hours_map, dict):
            continue

        sid = str(s["site_id"])
        stype = str(s["site_type"])
        # ALX LMO 对 Time Windows 同样强转 IDestinationData，供应商节点须跳过
        if stype == "SUPPLIER":
            continue
        # 按站点角色决定优先级，避免同一站点出现时间段重叠引发 ALX 校验拦截
        if stype == "CUSTOMER":
            key_order = [("receiving", "RECEIVING_AND_UNLOADING"), ("loading", "LOADING_AND_DISPATCHING")]
        elif stype == "FACTORY":
            key_order = [
                ("loading", "LOADING_AND_DISPATCHING"),
                ("shipping", "LOADING_AND_DISPATCHING"),
                ("production", "PRODUCTION"),
                ("receiving", "RECEIVING_AND_UNLOADING"),
            ]
        else:
            key_order = [
                ("shipping", "LOADING_AND_DISPATCHING"),
                ("loading", "LOADING_AND_DISPATCHING"),
                ("receiving", "RECEIVING_AND_UNLOADING"),
            ]

        seen_ops: set[str] = set()
        accepted_intervals: list[tuple[int, int]] = []
        for raw_key, op_enum in key_order:
            if raw_key not in hours_map or op_enum in seen_ops:
                continue
            span = str(hours_map[raw_key]).strip()
            if "-" not in span:
                continue
            start_raw, end_raw = span.split("-", 1)
            start_t = _normalize_hhmmss(start_raw)
            end_t = _normalize_hhmmss(end_raw)
            s_sec = _time_str_to_seconds(start_t)
            e_sec = _time_str_to_seconds(end_t)
            if e_sec <= s_sec:
                continue
            if any(not (e_sec <= os_sec or s_sec >= oe_sec) for os_sec, oe_sec in accepted_intervals):
                continue

            seen_ops.add(op_enum)
            accepted_intervals.append((s_sec, e_sec))
            win_idx += 1
            specs.append(
                AlxTimeWindowSpec(
                    window_id=f"Time Window {win_idx}",
                    facility_id=sid,
                    operation=op_enum,
                    start_time=start_t,
                    end_time=end_t,
                )
            )
    return specs
