"""声明式 ETL 数据源加载、多表装配、两级单位换算与 5 类工业脏数据清洗器。"""

from __future__ import annotations

import glob
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from engine.etl.config import (
    CleaningPolicySpec,
    CurrencyRateSpec,
    JoinSpec,
    SourceSpec,
    UnitConversionSpec,
)

AUDIT_COLS = ("_source_file", "_source_row_index", "_issue_code", "_issue_detail")


@dataclass
class TableCleanResult:
    """单表清洗输出与审计统计（严禁静默丢数据）。"""

    table_name: str
    clean_df: pd.DataFrame
    quarantine_df: pd.DataFrame
    input_rows: int
    repaired_rows: int = 0
    flagged_rows: int = 0
    converted_rows: int = 0
    missing_rates: dict[str, float] = field(default_factory=dict)
    issue_counts: dict[str, int] = field(default_factory=dict)


def _attach_issue_records(
    bad_df: pd.DataFrame,
    codes: list[str],
    details: list[str],
) -> pd.DataFrame:
    if bad_df.empty:
        return pd.DataFrame(columns=list(bad_df.columns) + ["_issue_code", "_issue_detail"])
    out = bad_df.copy()
    out["_issue_code"] = codes
    out["_issue_detail"] = details
    return out


def _compute_missing_rates(df: pd.DataFrame) -> dict[str, float]:
    if df.empty:
        return {}
    out: dict[str, float] = {}
    for col in df.columns:
        if str(col).startswith("_"):
            continue
        miss = float(df[col].isna().mean())
        if miss > 0.0:
            out[str(col)] = round(miss, 4)
    return out


def load_source_dataframe(spec: SourceSpec, base_dir: Path) -> pd.DataFrame:
    """按 ``SourceSpec`` 读取单文件或 glob 多文件分片并附带原始行定位索引。"""
    raw_pat = Path(spec.path)
    full_pat = str(raw_pat if raw_pat.is_absolute() else (base_dir / raw_pat))
    if any(ch in full_pat for ch in ("*", "?", "[")):
        matched = sorted(Path(p) for p in glob.glob(full_pat))
    else:
        p_single = Path(full_pat)
        matched = [p_single] if p_single.is_file() else []

    if not matched:
        raise FileNotFoundError(f"数据源 {spec.source_id} 未匹配到文件: {full_pat}")

    frames: list[pd.DataFrame] = []
    for fpath in matched:
        if spec.format == "csv":
            part = pd.read_csv(fpath, encoding=spec.encoding, keep_default_na=True)
        elif spec.format == "xlsx":
            part = pd.read_excel(fpath, sheet_name=spec.sheet_name)
        elif spec.format == "sqlite":
            if not spec.sql_table:
                raise ValueError(f"SQLite 数据源 {spec.source_id} 必须指定 sql_table")
            conn = sqlite3.connect(f"file:{fpath}?mode=ro", uri=True)
            try:
                part = pd.read_sql_query(f'SELECT * FROM "{spec.sql_table}"', conn)
            finally:
                conn.close()
        else:
            raise ValueError(f"不支持的格式: {spec.format}")

        part = part.copy()
        part["_source_file"] = fpath.name
        part["_source_row_index"] = np.arange(1, len(part) + 1, dtype=int)
        frames.append(part)

    return pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]


def apply_joins(
    sources_map: dict[str, pd.DataFrame],
    joins: list[JoinSpec],
) -> dict[str, pd.DataFrame]:
    """执行声明式多表关联装配（例如订单头 + 订单明细行）。"""
    assembled: dict[str, pd.DataFrame] = {}
    for j in joins:
        if j.left_source_id not in sources_map:
            raise KeyError(f"JoinSpec 缺少左表源: {j.left_source_id}")
        if j.right_source_id not in sources_map:
            raise KeyError(f"JoinSpec 缺少右表源: {j.right_source_id}")
        left_df = sources_map[j.left_source_id]
        right_df = sources_map[j.right_source_id].drop(
            columns=["_source_file", "_source_row_index"], errors="ignore"
        )
        merged = pd.merge(
            left_df,
            right_df,
            how=j.how,
            left_on=j.left_on,
            right_on=j.right_on,
            suffixes=j.suffixes,
        )
        assembled[j.target_table] = merged
    return assembled


def apply_column_mapping_and_defaults(
    df: pd.DataFrame,
    mapping: dict[str, str] | None,
    defaults: dict[str, Any] | None,
) -> pd.DataFrame:
    """应用字段重命名映射与默认值填充，保留其余行业扩展属性列。"""
    out = df.copy()
    if mapping:
        rename_dict = {src: dst for src, dst in mapping.items() if src in out.columns}
        if rename_dict:
            out = out.rename(columns=rename_dict)
    if defaults:
        for col, dval in defaults.items():
            if col not in out.columns:
                out[col] = dval
            else:
                out[col] = out[col].fillna(dval)
    return out


def apply_unit_conversion(
    df: pd.DataFrame,
    spec: UnitConversionSpec,
) -> tuple[pd.DataFrame, pd.DataFrame, int, int]:
    """执行两级单位换算：先匹配 ``(sku_id, raw_unit)``，未命中回退全局单位表。"""
    if df.empty or spec.unit_col is None or spec.unit_col not in df.columns:
        return df, pd.DataFrame(), 0, 0

    work = df.copy()
    has_sku = spec.sku_col is not None and spec.sku_col in work.columns
    bad_indices: list[int] = []
    bad_codes: list[str] = []
    bad_details: list[str] = []
    converted = 0
    flagged = 0

    factors: list[float | None] = []
    for idx, row in work.iterrows():
        raw_u = row.get(spec.unit_col)
        if raw_u is None or (isinstance(raw_u, float) and math.isnan(raw_u)) or not str(raw_u).strip():
            factors.append(1.0)
            continue
        u_str = str(raw_u).strip()
        if u_str == spec.target_unit:
            factors.append(1.0)
            continue

        sku_str = str(row.get(spec.sku_col)).strip() if has_sku and pd.notna(row.get(spec.sku_col)) else ""
        factor: float | None = None
        if sku_str and sku_str in spec.sku_unit_factors:
            factor = spec.sku_unit_factors[sku_str].get(u_str)
        if factor is None:
            factor = spec.global_unit_factors.get(u_str)

        if factor is None:
            if spec.unknown_unit_action == "quarantine":
                bad_indices.append(int(idx))
                bad_codes.append("UNKNOWN_UNIT")
                bad_details.append(f"SKU={sku_str or '*'} 未知计量单位 '{u_str}'")
                factors.append(None)
            else:
                flagged += 1
                factors.append(1.0)
        else:
            converted += 1
            factors.append(float(factor))

    q_df = (
        _attach_issue_records(work.loc[bad_indices], bad_codes, bad_details)
        if bad_indices
        else pd.DataFrame()
    )
    if bad_indices:
        work = work.drop(index=bad_indices).copy()
        valid_factors = [f for f in factors if f is not None]
    else:
        valid_factors = [f if f is not None else 1.0 for f in factors]

    factor_arr = np.array(valid_factors, dtype=float)
    for qcol in spec.qty_cols:
        if qcol in work.columns:
            vals = pd.to_numeric(work[qcol], errors="coerce").to_numpy(dtype=float)
            work[qcol] = np.round(vals * factor_arr, 6)
    work[spec.unit_col] = spec.target_unit
    return work.reset_index(drop=True), q_df, converted, flagged


def apply_currency_conversion(
    df: pd.DataFrame,
    spec: CurrencyRateSpec,
) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    """将多币种金额列折算至目标币种。"""
    if df.empty or spec.currency_col is None or spec.currency_col not in df.columns or not spec.amount_cols:
        return df, pd.DataFrame(), 0

    work = df.copy()
    bad_indices: list[int] = []
    bad_codes: list[str] = []
    bad_details: list[str] = []
    converted = 0
    rates: list[float | None] = []

    for idx, row in work.iterrows():
        raw_c = row.get(spec.currency_col)
        if raw_c is None or (isinstance(raw_c, float) and math.isnan(raw_c)) or not str(raw_c).strip():
            rates.append(1.0)
            continue
        c_str = str(raw_c).strip().upper()
        rate = spec.rates_to_target.get(c_str)
        if rate is None:
            bad_indices.append(int(idx))
            bad_codes.append("UNKNOWN_CURRENCY")
            bad_details.append(f"未知币种 '{c_str}'")
            rates.append(None)
        else:
            if c_str != spec.target_currency.upper():
                converted += 1
            rates.append(float(rate))

    q_df = (
        _attach_issue_records(work.loc[bad_indices], bad_codes, bad_details)
        if bad_indices
        else pd.DataFrame()
    )
    if bad_indices:
        work = work.drop(index=bad_indices).copy()
        valid_rates = np.array([r for r in rates if r is not None], dtype=float)
    else:
        valid_rates = np.array([r if r is not None else 1.0 for r in rates], dtype=float)

    for acol in spec.amount_cols:
        if acol in work.columns:
            vals = pd.to_numeric(work[acol], errors="coerce").to_numpy(dtype=float)
            work[acol] = np.round(vals * valid_rates, 4)
    work[spec.currency_col] = spec.target_currency
    return work.reset_index(drop=True), q_df, converted


def load_geo_lookup(path_str: str | None, base_dir: Path) -> dict[str, tuple[float, float]]:
    """加载城市坐标参考词典 ``city -> (lat, lon)``。"""
    if not path_str:
        return {}
    p = Path(path_str)
    if not p.is_absolute():
        p = base_dir / p
    if not p.is_file():
        raise FileNotFoundError(f"未找到城市经纬度词典文件: {p}")
    df = pd.read_csv(p, keep_default_na=True)
    out: dict[str, tuple[float, float]] = {}
    for _, r in df.iterrows():
        city = str(r.get("city", "")).strip()
        if city and pd.notna(r.get("latitude")) and pd.notna(r.get("longitude")):
            out[city.lower()] = (float(r["latitude"]), float(r["longitude"]))
    return out


def _parse_flexible_dt(val: Any, tz: ZoneInfo) -> datetime | None:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return None
    if isinstance(val, pd.Timestamp):
        dt = val.to_pydatetime()
        return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)
    if isinstance(val, datetime):
        return val.replace(tzinfo=tz) if val.tzinfo is None else val.astimezone(tz)
    if isinstance(val, (int, float)) and 20000 <= float(val) <= 80000:
        dt = datetime(1899, 12, 30) + timedelta(days=float(val))
        return dt.replace(tzinfo=tz)

    text = str(val).strip()
    if not text or text.lower() in {"nan", "none", "nat"}:
        return None
    try:
        num_val = float(text)
        if 20000.0 <= num_val <= 80000.0:
            return (datetime(1899, 12, 30) + timedelta(days=num_val)).replace(tzinfo=tz)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(text)
        return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)
    except ValueError:
        pass
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d", "%m/%d/%y %H:%M:%S", "%m/%d/%Y %H:%M"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    ts = pd.to_datetime(text, errors="coerce")
    if pd.isna(ts):
        return None
    dt = ts.to_pydatetime()
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)


def clean_sites(
    df: pd.DataFrame,
    geo_lookup: dict[str, tuple[float, float]],
    policy: CleaningPolicySpec,
    default_tz: str,
) -> TableCleanResult:
    """清洗节点表：校验坐标缺失/越界与 0 坐标，支持按城市词典补全或隔离。"""
    work = df.copy()
    miss_rates = _compute_missing_rates(work)
    if "timezone" not in work.columns:
        work["timezone"] = default_tz
    else:
        work["timezone"] = work["timezone"].fillna(default_tz)

    repaired = 0
    flagged = 0
    bad_idx: list[int] = []
    bad_codes: list[str] = []
    bad_details: list[str] = []

    for idx, r in work.iterrows():
        sid = str(r.get("site_id", "")).strip()
        stype = str(r.get("site_type", "")).strip().upper()
        if not sid or stype not in {"SUPPLIER", "FACTORY", "DC", "CROSS_DOCK", "CUSTOMER"}:
            bad_idx.append(int(idx))
            bad_codes.append("INVALID_SITE")
            bad_details.append(f"非法站点编码或角色: site_id='{sid}', site_type='{stype}'")
            continue

        lat = pd.to_numeric(r.get("latitude"), errors="coerce")
        lon = pd.to_numeric(r.get("longitude"), errors="coerce")
        coord_bad = (
            pd.isna(lat)
            or pd.isna(lon)
            or not (-90.0 <= float(lat) <= 90.0)
            or not (-180.0 <= float(lon) <= 180.0)
            or (abs(float(lat)) < 1e-6 and abs(float(lon)) < 1e-6)
        )
        if coord_bad:
            city_key = str(r.get("city", "") or r.get("site_name", "")).strip().lower()
            hit = geo_lookup.get(city_key)
            if hit is not None:
                work.at[idx, "latitude"] = hit[0]
                work.at[idx, "longitude"] = hit[1]
                repaired += 1
            elif policy.geo_missing_action == "lookup_then_quarantine":
                bad_idx.append(int(idx))
                bad_codes.append("INVALID_GEO")
                bad_details.append(f"站点 {sid} 坐标缺失或越界 ({lat}, {lon}) 且城市 '{city_key}' 未命中词典")
            else:
                flagged += 1

    q_df = _attach_issue_records(work.loc[bad_idx], bad_codes, bad_details) if bad_idx else pd.DataFrame()
    clean_df = work.drop(index=bad_idx).reset_index(drop=True) if bad_idx else work.reset_index(drop=True)
    issues = {c: bad_codes.count(c) for c in set(bad_codes)}
    return TableCleanResult("sites", clean_df, q_df, len(work), repaired, flagged, 0, miss_rates, issues)


def clean_products(df: pd.DataFrame) -> TableCleanResult:
    """清洗物料主数据：校验编码、基准单位枚举及正值物理换算字段。"""
    work = df.copy()
    miss_rates = _compute_missing_rates(work)
    bad_idx: list[int] = []
    bad_codes: list[str] = []
    bad_details: list[str] = []

    for idx, r in work.iterrows():
        sku = str(r.get("sku_id", "")).strip()
        bunit = str(r.get("base_unit", "")).strip()
        wt = pd.to_numeric(r.get("unit_weight_kg"), errors="coerce")
        vol = pd.to_numeric(r.get("unit_volume_m3"), errors="coerce")
        upp = pd.to_numeric(r.get("units_per_pallet"), errors="coerce")
        if not sku or bunit not in {"pcs", "kg", "m3", "pallet"}:
            bad_idx.append(int(idx))
            bad_codes.append("INVALID_PRODUCT")
            bad_details.append(f"物料 {sku} 编码为空或 base_unit='{bunit}' 非法")
        elif pd.isna(wt) or float(wt) <= 0 or pd.isna(vol) or float(vol) <= 0 or pd.isna(upp) or float(upp) <= 0:
            bad_idx.append(int(idx))
            bad_codes.append("INVALID_PRODUCT_PHYS")
            bad_details.append(f"物料 {sku} 重量/体积/托盘换算必须大于 0")

    q_df = _attach_issue_records(work.loc[bad_idx], bad_codes, bad_details) if bad_idx else pd.DataFrame()
    clean_df = work.drop(index=bad_idx).reset_index(drop=True) if bad_idx else work.reset_index(drop=True)
    issues = {c: bad_codes.count(c) for c in set(bad_codes)}
    return TableCleanResult("products", clean_df, q_df, len(work), 0, 0, 0, miss_rates, issues)


def clean_bom(df: pd.DataFrame, valid_skus: set[str], policy: CleaningPolicySpec) -> TableCleanResult:
    """清洗 BOM：拦截孤儿成品/原料、自循环 BOM 及非正用量。"""
    if df.empty:
        return TableCleanResult("bom", df.copy(), pd.DataFrame(), 0)
    work = df.copy()
    miss_rates = _compute_missing_rates(work)
    bad_idx: list[int] = []
    bad_codes: list[str] = []
    bad_details: list[str] = []
    flagged = 0

    for idx, r in work.iterrows():
        fg = str(r.get("finished_sku_id", "")).strip()
        comp = str(r.get("component_sku_id", "")).strip()
        qty = pd.to_numeric(r.get("component_qty"), errors="coerce")
        if fg not in valid_skus or comp not in valid_skus:
            if policy.orphan_action == "quarantine":
                bad_idx.append(int(idx))
                bad_codes.append("ORPHAN_SKU")
                bad_details.append(f"BOM 引用未知物料: finished='{fg}', component='{comp}'")
            else:
                flagged += 1
        elif fg == comp:
            bad_idx.append(int(idx))
            bad_codes.append("BOM_CYCLE")
            bad_details.append(f"BOM 存在自循环: {fg}")
        elif pd.isna(qty) or float(qty) <= 0:
            bad_idx.append(int(idx))
            bad_codes.append("NON_POSITIVE_QTY")
            bad_details.append(f"BOM 组件用量非正: {qty}")

    q_df = _attach_issue_records(work.loc[bad_idx], bad_codes, bad_details) if bad_idx else pd.DataFrame()
    clean_df = work.drop(index=bad_idx).reset_index(drop=True) if bad_idx else work.reset_index(drop=True)
    issues = {c: bad_codes.count(c) for c in set(bad_codes)}
    return TableCleanResult("bom", clean_df, q_df, len(work), 0, flagged, 0, miss_rates, issues)


def clean_inventory_policies(
    df: pd.DataFrame,
    valid_sites: set[str],
    valid_skus: set[str],
    policy: CleaningPolicySpec,
) -> TableCleanResult:
    """清洗库存策略：拦截孤儿站点/SKU，按策略处理负初始库存与负安全库存。"""
    if df.empty:
        return TableCleanResult("inventory_policies", df.copy(), pd.DataFrame(), 0)
    work = df.copy()
    miss_rates = _compute_missing_rates(work)
    bad_idx: list[int] = []
    bad_codes: list[str] = []
    bad_details: list[str] = []
    repaired = 0
    flagged = 0

    for idx, r in work.iterrows():
        fid = str(r.get("facility_id", "")).strip()
        sku = str(r.get("sku_id", "")).strip()
        if fid not in valid_sites or sku not in valid_skus:
            if policy.orphan_action == "quarantine":
                bad_idx.append(int(idx))
                bad_codes.append("ORPHAN_FK")
                bad_details.append(f"库存策略引用未知节点或物料: facility='{fid}', sku='{sku}'")
            else:
                flagged += 1
            continue

        init_oh = pd.to_numeric(r.get("initial_on_hand"), errors="coerce")
        ss = pd.to_numeric(r.get("safety_stock_s"), errors="coerce")
        has_neg = (pd.notna(init_oh) and float(init_oh) < 0) or (pd.notna(ss) and float(ss) < 0)
        if has_neg:
            if policy.negative_stock_action == "clamp_zero":
                if pd.notna(init_oh) and float(init_oh) < 0:
                    work.at[idx, "initial_on_hand"] = 0.0
                if pd.notna(ss) and float(ss) < 0:
                    work.at[idx, "safety_stock_s"] = 0.0
                repaired += 1
            elif policy.negative_stock_action == "quarantine":
                bad_idx.append(int(idx))
                bad_codes.append("NEGATIVE_STOCK")
                bad_details.append(f"节点 {fid} 物料 {sku} 存在负库存或负安全库存 ({init_oh}, {ss})")
            else:
                flagged += 1

    q_df = _attach_issue_records(work.loc[bad_idx], bad_codes, bad_details) if bad_idx else pd.DataFrame()
    clean_df = work.drop(index=bad_idx).reset_index(drop=True) if bad_idx else work.reset_index(drop=True)
    issues = {c: bad_codes.count(c) for c in set(bad_codes)}
    return TableCleanResult("inventory_policies", clean_df, q_df, len(work), repaired, flagged, 0, miss_rates, issues)


def clean_foreign_key_table(
    table_name: str,
    df: pd.DataFrame,
    fk_checks: list[tuple[str, set[str], str]],
    policy: CleaningPolicySpec,
) -> TableCleanResult:
    """通用外键完整性清洗器（适用于 ``transport_lanes`` / ``supplier_catalog`` / ``production_lines``）。"""
    if df.empty:
        return TableCleanResult(table_name, df.copy(), pd.DataFrame(), 0)
    work = df.copy()
    miss_rates = _compute_missing_rates(work)
    bad_idx: list[int] = []
    bad_codes: list[str] = []
    bad_details: list[str] = []
    flagged = 0

    for idx, r in work.iterrows():
        broken: tuple[str, str] | None = None
        for col, valid_set, code in fk_checks:
            if col in work.columns:
                val = str(r.get(col, "")).strip()
                if val not in valid_set:
                    broken = (code, f"{col}='{val}' 不存在于主数据")
                    break
        if broken is not None:
            if policy.orphan_action == "quarantine":
                bad_idx.append(int(idx))
                bad_codes.append(broken[0])
                bad_details.append(broken[1])
            else:
                flagged += 1

    q_df = _attach_issue_records(work.loc[bad_idx], bad_codes, bad_details) if bad_idx else pd.DataFrame()
    clean_df = work.drop(index=bad_idx).reset_index(drop=True) if bad_idx else work.reset_index(drop=True)
    issues = {c: bad_codes.count(c) for c in set(bad_codes)}
    return TableCleanResult(table_name, clean_df, q_df, len(work), 0, flagged, 0, miss_rates, issues)


def clean_demand_orders(
    df: pd.DataFrame,
    valid_customers: set[str],
    valid_skus: set[str],
    policy: CleaningPolicySpec,
    tz: ZoneInfo,
) -> TableCleanResult:
    """清洗订单明细：日期归一化、孤儿拦截、非正量拦截、逆序交期修复与极值防护。"""
    work = df.copy()
    miss_rates = _compute_missing_rates(work)
    bad_idx: list[int] = []
    bad_codes: list[str] = []
    bad_details: list[str] = []
    repaired = 0
    flagged = 0

    for idx, r in work.iterrows():
        cid = str(r.get("customer_id", "")).strip()
        sku = str(r.get("sku_id", "")).strip()
        if cid not in valid_customers:
            if policy.orphan_action == "quarantine":
                bad_idx.append(int(idx))
                bad_codes.append("ORPHAN_CUSTOMER")
                bad_details.append(f"未知客户编码 '{cid}'")
                continue
            flagged += 1
        if sku not in valid_skus:
            if policy.orphan_action == "quarantine":
                bad_idx.append(int(idx))
                bad_codes.append("ORPHAN_SKU")
                bad_details.append(f"未知物料编码 '{sku}'")
                continue
            flagged += 1

        qty = pd.to_numeric(r.get("order_qty"), errors="coerce")
        if pd.isna(qty) or float(qty) <= 0.0:
            if policy.non_positive_qty_action == "quarantine":
                bad_idx.append(int(idx))
                bad_codes.append("NON_POSITIVE_QTY")
                bad_details.append(f"订单量非正或非数值: {r.get('order_qty')}")
                continue
            flagged += 1

        c_dt = _parse_flexible_dt(r.get("order_created_at"), tz)
        d_dt = _parse_flexible_dt(r.get("customer_due_at"), tz)
        if c_dt is None or d_dt is None:
            bad_idx.append(int(idx))
            bad_codes.append("BAD_DATE")
            bad_details.append(
                f"无法解析日期: created='{r.get('order_created_at')}', due='{r.get('customer_due_at')}'"
            )
            continue

        if d_dt < c_dt:
            if policy.due_before_create_action == "clamp_due":
                d_dt = c_dt + timedelta(hours=float(policy.default_lead_time_hours))
                repaired += 1
            elif policy.due_before_create_action == "quarantine":
                bad_idx.append(int(idx))
                bad_codes.append("DUE_BEFORE_CREATE")
                bad_details.append(f"交付截止时间早于下单时间: {d_dt.isoformat()} < {c_dt.isoformat()}")
                continue
            else:
                flagged += 1

        work.at[idx, "order_created_at"] = c_dt.isoformat()
        work.at[idx, "customer_due_at"] = d_dt.isoformat()

    q_df = _attach_issue_records(work.loc[bad_idx], bad_codes, bad_details) if bad_idx else pd.DataFrame()
    clean_df = work.drop(index=bad_idx).copy() if bad_idx else work.copy()
    issues = {c: bad_codes.count(c) for c in set(bad_codes)}

    # 极值检测（仅在非豁免波次中按分组检测，默认 outlier_action="flag" 不误删真实业务峰值）
    if not clean_df.empty and policy.outlier_method != "none":
        clean_df["_outlier_flag"] = False
        exempt = set(policy.outlier_exempt_waves)
        wave_col = "demand_wave" if "demand_wave" in clean_df.columns else None
        eligible_mask = (
            ~clean_df[wave_col].astype(str).isin(exempt)
            if (wave_col is not None and exempt)
            else pd.Series(True, index=clean_df.index)
        )
        grp_cols = [c for c in policy.outlier_group_cols if c in clean_df.columns]
        elig_df = clean_df.loc[eligible_mask].copy()

        outlier_caps: dict[int, float] = {}
        groups = elig_df.groupby(grp_cols, sort=False) if grp_cols else [(None, elig_df)]
        for _, grp in groups:
            if len(grp) < 4:
                continue
            vals = pd.to_numeric(grp["order_qty"], errors="coerce").to_numpy(dtype=float)
            if policy.outlier_method == "modified_zscore":
                med = float(np.median(vals))
                mad = float(np.median(np.abs(vals - med)))
                if mad > 1e-9:
                    z = 0.6745 * (vals - med) / mad
                    upper = med + policy.outlier_threshold * mad / 0.6745
                else:
                    std = float(np.std(vals))
                    if std <= 1e-9:
                        continue
                    z = (vals - med) / std
                    upper = med + policy.outlier_threshold * std
                bad_mask = z > policy.outlier_threshold
            else:
                q1, q3 = np.percentile(vals, [25.0, 75.0])
                iqr = float(q3 - q1)
                if iqr <= 1e-9:
                    continue
                upper = float(q3 + policy.outlier_threshold * iqr)
                bad_mask = vals > upper

            for row_idx in grp.index[bad_mask]:
                outlier_caps[int(row_idx)] = round(float(upper), 2)

        if outlier_caps:
            out_indices = sorted(outlier_caps.keys())
            if policy.outlier_action == "flag":
                clean_df.loc[out_indices, "_outlier_flag"] = True
                flagged += len(out_indices)
            elif policy.outlier_action == "cap":
                for oi, uval in outlier_caps.items():
                    clean_df.at[oi, "order_qty"] = uval
                    clean_df.at[oi, "_outlier_flag"] = True
                repaired += len(out_indices)
            elif policy.outlier_action == "quarantine":
                q_out = _attach_issue_records(
                    clean_df.loc[out_indices],
                    ["OUTLIER_QTY"] * len(out_indices),
                    [f"order_qty={clean_df.at[oi, 'order_qty']} 超出上限 {outlier_caps[oi]}" for oi in out_indices],
                )
                q_df = pd.concat([q_df, q_out], ignore_index=True) if not q_df.empty else q_out
                clean_df = clean_df.drop(index=out_indices)
                issues["OUTLIER_QTY"] = len(out_indices)

    return TableCleanResult(
        "demand_orders",
        clean_df.reset_index(drop=True),
        q_df.reset_index(drop=True) if not q_df.empty else q_df,
        len(work),
        repaired,
        flagged,
        0,
        miss_rates,
        issues,
    )
