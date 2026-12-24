"""历史真实年度基线输入与多引擎误差评估器（零案例硬编码）。

职责：
1. 加载与校验历史真值（``period_actuals.csv`` 与可选 ``cost_actuals.{json,yaml,csv}``）；
2. 同时兼容评估快循环结果 ``FastLoopResult`` 与 anyLogistix 导出结果 ``AlxScenarioMetrics``；
3. 计算分项与加权综合 ``WAPE``、``MAPE``、``Bias``，并输出四维（提前期、换型耗时、安全库存、运价）可行动诊断结论。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
import yaml
from pydantic import BaseModel, Field

from engine.adapters._calendar import resolve_tz, to_aware_dt
from engine.parsers.alx_results import AlxScenarioMetrics
from engine.scenario_loader import CaseBundle, CaseManifest
from engine.sop.fast_loop import FastLoopResult

PERIOD_METRIC_COLS = (
    "actual_shipped_qty",
    "actual_produced_qty",
    "actual_avg_inventory",
    "actual_otif",
    "actual_changeover_hours",
    "actual_lead_time_hours",
)

COST_METRIC_KEYS = (
    "production_cost",
    "transportation_cost",
    "changeover_cost",
    "inventory_holding_cost",
    "total_cost",
)


@dataclass
class HistoricalBaseline:
    """历史真实年度基线数据载体。"""

    period_actuals: pd.DataFrame
    cost_actuals: dict[str, float] = field(default_factory=dict)
    currency: str = "CNY"
    source_dir: Path | None = None


class MetricErrorRecord(BaseModel):
    """单个指标的误差统计。"""

    metric_name: str
    scope: Literal["period_series", "aggregate", "cost_summary"]
    n_points: int = Field(ge=1)
    actual_mean: float
    sim_mean: float
    wape: float = Field(ge=0.0)
    mape: float = Field(ge=0.0)
    bias: float
    weight: float = Field(default=1.0, ge=0.0)


class CalibrationEvaluation(BaseModel):
    """仿真结果相对历史真值的整体评估结果。"""

    engine_kind: Literal["fast_loop", "alx"]
    scenario_id: str
    currency: str
    overall_loss: float = Field(ge=0.0)
    metric_errors: list[MetricErrorRecord] = Field(default_factory=list)
    diagnoses: list[str] = Field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump()


def _normalize_period_actuals(df: pd.DataFrame) -> pd.DataFrame:
    if "period_id" not in df.columns:
        raise ValueError("period_actuals 缺少必填列 'period_id'")
    out = df.copy()
    out["period_id"] = out["period_id"].astype(str).str.strip()
    if "site_id" not in out.columns:
        out["site_id"] = "ALL"
    else:
        out["site_id"] = out["site_id"].fillna("ALL").astype(str).str.strip().replace({"": "ALL", "nan": "ALL"})
    if "sku_family" not in out.columns:
        out["sku_family"] = "ALL"
    else:
        out["sku_family"] = out["sku_family"].fillna("ALL").astype(str).str.strip().replace({"": "ALL", "nan": "ALL"})

    for col in PERIOD_METRIC_COLS:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    return out


def _load_cost_actuals_file(actuals_dir: Path) -> tuple[dict[str, float], str | None]:
    cost_map: dict[str, float] = {}
    currency: str | None = None

    json_path = actuals_dir / "cost_actuals.json"
    yaml_path = actuals_dir / "cost_actuals.yaml"
    yml_path = actuals_dir / "cost_actuals.yml"
    csv_path = actuals_dir / "cost_actuals.csv"

    raw_obj: dict[str, Any] | None = None
    if json_path.is_file():
        raw_obj = json.loads(json_path.read_text(encoding="utf-8"))
    elif yaml_path.is_file():
        raw_obj = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    elif yml_path.is_file():
        raw_obj = yaml.safe_load(yml_path.read_text(encoding="utf-8"))
    elif csv_path.is_file():
        cdf = pd.read_csv(csv_path)
        if {"metric", "value"}.issubset(cdf.columns):
            raw_obj = {str(r["metric"]).strip(): r["value"] for _, r in cdf.iterrows()}
        elif len(cdf) >= 1:
            raw_obj = dict(cdf.iloc[0].to_dict())

    if isinstance(raw_obj, dict):
        if raw_obj.get("currency"):
            currency = str(raw_obj["currency"]).strip().upper()
        for k, v in raw_obj.items():
            if k == "currency" or v is None:
                continue
            try:
                fval = float(v)
                if np.isfinite(fval):
                    cost_map[str(k).strip()] = fval
            except (TypeError, ValueError):
                continue
    return cost_map, currency


def load_historical_baseline(
    actuals_dir: Path | str,
    default_currency: str = "CNY",
) -> HistoricalBaseline:
    """从目录加载历史真实基准（``period_actuals.csv`` + 可选 ``cost_actuals.*``）。"""
    base_dir = Path(actuals_dir)
    period_path = base_dir / "period_actuals.csv"
    if not period_path.is_file():
        raise FileNotFoundError(f"历史基线目录缺少 period_actuals.csv: {period_path}")

    period_df = _normalize_period_actuals(pd.read_csv(period_path))
    cost_actuals, detected_currency = _load_cost_actuals_file(base_dir)
    return HistoricalBaseline(
        period_actuals=period_df,
        cost_actuals=cost_actuals,
        currency=(detected_currency or default_currency).upper(),
        source_dir=base_dir,
    )


def _currency_scale(from_currency: str, to_currency: str, cny_per_usd: float) -> float:
    src = from_currency.strip().upper()
    dst = to_currency.strip().upper()
    if src == dst:
        return 1.0
    rate = float(cny_per_usd)
    if rate <= 0:
        raise ValueError(f"cny_per_usd 必须 > 0，当前为 {cny_per_usd}")
    if src == "USD" and dst == "CNY":
        return rate
    if src == "CNY" and dst == "USD":
        return 1.0 / rate
    raise ValueError(f"暂不支持货币转换: {src} -> {dst}")


def _compute_pair_error(
    metric_name: str,
    scope: Literal["period_series", "aggregate", "cost_summary"],
    actual_vals: list[float],
    sim_vals: list[float],
    weight: float,
) -> MetricErrorRecord | None:
    if not actual_vals or len(actual_vals) != len(sim_vals):
        return None
    a = np.asarray(actual_vals, dtype=np.float64)
    s = np.asarray(sim_vals, dtype=np.float64)
    abs_err = np.abs(s - a)
    denom_sum = max(float(np.abs(a).sum()), 1e-6)
    denom_pts = np.maximum(np.abs(a), 1e-6)

    wape = float(abs_err.sum() / denom_sum)
    mape = float(np.mean(abs_err / denom_pts))
    bias = float(np.sum(s - a) / denom_sum)

    return MetricErrorRecord(
        metric_name=metric_name,
        scope=scope,
        n_points=len(actual_vals),
        actual_mean=round(float(np.mean(a)), 6),
        sim_mean=round(float(np.mean(s)), 6),
        wape=round(wape, 6),
        mape=round(mape, 6),
        bias=round(bias, 6),
        weight=float(weight),
    )


def _dt_to_period_id(raw_ts: Any, horizon_start_dt: Any, tz: Any, horizon_weeks: int) -> str:
    dt = to_aware_dt(raw_ts, tz)
    delta_days = (dt - horizon_start_dt).total_seconds() / 86400.0
    wk = int(delta_days // 7.0) + 1
    wk_clamped = max(1, min(int(horizon_weeks), wk))
    return f"W{wk_clamped:02d}"


def _build_diagnoses(errors: list[MetricErrorRecord], overall_loss: float) -> list[str]:
    err_map = {e.metric_name: e for e in errors}
    diagnoses: list[str] = []

    otif_err = err_map.get("actual_otif")
    lt_err = err_map.get("actual_lead_time_hours")
    if (otif_err and abs(otif_err.bias) > 0.03) or (lt_err and abs(lt_err.bias) > 0.05):
        if (otif_err and otif_err.bias > 0.03) or (lt_err and lt_err.bias < -0.05):
            diagnoses.append(
                "[提前期/在途耗时] 仿真 OTIF 偏高或全链路交期偏短，建议上调 lead_time 乘子以对齐真实供应商及干线时效。"
            )
        else:
            diagnoses.append(
                "[提前期/在途耗时] 仿真 OTIF 偏低或交期偏长，建议下调 lead_time 乘子或核查排程截单设置。"
            )

    co_err = err_map.get("actual_changeover_hours") or err_map.get("changeover_cost")
    if co_err and abs(co_err.bias) > 0.05:
        direction = "上调" if co_err.bias < 0 else "下调"
        diagnoses.append(
            f"[换型耗时] {co_err.metric_name} 相对历史偏差 Bias={co_err.bias:+.3f}，建议{direction} changeover_time 乘子。"
        )

    inv_err = err_map.get("actual_avg_inventory") or err_map.get("inventory_holding_cost")
    if inv_err and abs(inv_err.bias) > 0.05:
        direction = "上调" if inv_err.bias < 0 else "下调"
        diagnoses.append(
            f"[安全库存水平] {inv_err.metric_name} 相对历史偏差 Bias={inv_err.bias:+.3f}，建议{direction} inventory 乘子。"
        )

    tx_err = err_map.get("transportation_cost")
    if tx_err and abs(tx_err.bias) > 0.05:
        direction = "上调" if tx_err.bias < 0 else "下调"
        diagnoses.append(
            f"[干线及末端运价] 运输成本偏差 Bias={tx_err.bias:+.3f}，建议{direction} transport_cost 乘子。"
        )

    if not diagnoses:
        if overall_loss <= 0.05:
            diagnoses.append("[整体拟合良好] 各主要物理与成本指标加权 WAPE 均处于 5% 以内。")
        else:
            diagnoses.append("[结构性残差提示] 四维参数已较接近局部最优，剩余偏差可能来自事件停机或 BOM 结构差异。")

    return diagnoses


def _extract_fast_loop_sim_tables(
    bundle: CaseBundle,
    fast_result: FastLoopResult,
) -> dict[str, Any]:
    """从 FastLoopResult 提取按 (period_id, site_id, sku_family) 可切片的模拟指标。"""
    tz = resolve_tz(bundle.manifest.timezone)
    h_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    h_weeks = int(bundle.manifest.horizon_weeks)

    sku_to_fam = {str(r["sku_id"]): str(r["product_family"]) for _, r in bundle.products.iterrows()}
    orders_meta = (
        fast_result.orders_trace_df[["trace_id", "sku_id", "order_qty", "order_created_at"]].drop_duplicates("trace_id")
        if not fast_result.orders_trace_df.empty
        else pd.DataFrame(columns=["trace_id", "sku_id", "order_qty", "order_created_at"])
    )

    # 1. 产量与换型小时（按工厂与周期）
    prod_rows: list[dict[str, Any]] = []
    co_rows: list[dict[str, Any]] = []
    if not fast_result.plant_orders_df.empty:
        po = fast_result.plant_orders_df.copy()
        if not fast_result.wo_feedback_df.empty:
            wf = fast_result.wo_feedback_df[
                ["trace_id", "completed_qty", "changeover_minutes", "actual_finish_at"]
            ].copy()
            merged_wo = po.merge(wf, on="trace_id", how="left")
        else:
            merged_wo = po.copy()
            merged_wo["completed_qty"] = merged_wo["planned_qty"]
            merged_wo["changeover_minutes"] = 0.0

        merged_wo["completed_qty"] = pd.to_numeric(merged_wo["completed_qty"], errors="coerce").fillna(
            pd.to_numeric(merged_wo["planned_qty"], errors="coerce").fillna(0.0)
        )
        merged_wo["co_hours"] = pd.to_numeric(merged_wo["changeover_minutes"], errors="coerce").fillna(0.0) / 60.0
        merged_wo["sku_family"] = merged_wo["sku_id"].astype(str).map(sku_to_fam).fillna("ALL")
        merged_wo["site_id"] = merged_wo["factory_id"].astype(str)

        for _, r in merged_wo.iterrows():
            ts_wo = r["actual_finish_at"] if pd.notna(r.get("actual_finish_at")) else r.get("earliest_start_at")
            pid = _dt_to_period_id(ts_wo, h_start, tz, h_weeks)
            prod_rows.append(
                {
                    "period_id": pid,
                    "site_id": r["site_id"],
                    "sku_family": r["sku_family"],
                    "val": float(r["completed_qty"]),
                }
            )
            co_rows.append(
                {
                    "period_id": pid,
                    "site_id": r["site_id"],
                    "sku_family": r["sku_family"],
                    "val": float(r["co_hours"]),
                }
            )

    # 2. 交付发运量、OTIF 与全链路交期（小时）
    ship_rows: list[dict[str, Any]] = []
    otif_rows: list[dict[str, Any]] = []
    lt_rows: list[dict[str, Any]] = []
    if not fast_result.lastmile_schedule_df.empty:
        lm = fast_result.lastmile_schedule_df.copy()
        lm_m = lm.merge(orders_meta, on="trace_id", how="left")
        lm_m["order_qty"] = pd.to_numeric(lm_m["order_qty"], errors="coerce").fillna(0.0)
        lm_m["late_minutes"] = pd.to_numeric(lm_m["late_minutes"], errors="coerce").fillna(0.0)
        lm_m["sku_family"] = lm_m["sku_id"].astype(str).map(sku_to_fam).fillna("ALL")
        for _, r in lm_m.iterrows():
            ts_ref = r["actual_delivery_at"] if pd.notna(r.get("actual_delivery_at")) else r.get("order_created_at")
            pid = _dt_to_period_id(ts_ref, h_start, tz, h_weeks)
            site_dc = str(r.get("dc_site_id") or "ALL")
            fam = str(r["sku_family"])
            ship_rows.append({"period_id": pid, "site_id": site_dc, "sku_family": fam, "val": float(r["order_qty"])})
            otif_rows.append(
                {
                    "period_id": pid,
                    "site_id": site_dc,
                    "sku_family": fam,
                    "val": 1.0 if float(r["late_minutes"]) <= 0.0 else 0.0,
                }
            )
            if pd.notna(r.get("order_created_at")) and pd.notna(r.get("actual_delivery_at")):
                c_dt = to_aware_dt(r["order_created_at"], tz)
                d_dt = to_aware_dt(r["actual_delivery_at"], tz)
                lt_h = max(0.0, (d_dt - c_dt).total_seconds() / 3600.0)
                lt_rows.append({"period_id": pid, "site_id": site_dc, "sku_family": fam, "val": float(lt_h)})
    elif not fast_result.interplant_flows_df.empty:
        fl = fast_result.interplant_flows_df.copy()
        fl["sku_family"] = fl["sku_id"].astype(str).map(sku_to_fam).fillna("ALL")
        for _, r in fl.iterrows():
            pid = _dt_to_period_id(r["depart_at"], h_start, tz, h_weeks)
            ship_rows.append(
                {
                    "period_id": pid,
                    "site_id": str(r["dest_site_id"]),
                    "sku_family": str(r["sku_family"]),
                    "val": float(r["shipped_qty"]),
                }
            )

    # 3. 策略平均在库水平（与 (s, S) 及初始库存线性联动）
    inv_df = bundle.inventory_policies.copy()
    inv_df["sku_family"] = inv_df["sku_id"].astype(str).map(sku_to_fam).fillna("ALL")
    inv_df["expected_level"] = (
        0.35 * pd.to_numeric(inv_df["initial_on_hand"], errors="coerce").fillna(0.0)
        + 0.65
        * 0.5
        * (
            pd.to_numeric(inv_df["safety_stock_s"], errors="coerce").fillna(0.0)
            + pd.to_numeric(inv_df["target_max_S"], errors="coerce").fillna(0.0)
        )
    )

    # 4. 换型成本估算（用于 cost_actuals 中的 changeover_cost 校验）
    co_hours_total = float(fast_result.summary.get("changeover_hours", 0.0))
    if not bundle.changeover_matrix.empty:
        co_df = bundle.changeover_matrix
        pos = co_df[pd.to_numeric(co_df["changeover_minutes"], errors="coerce").fillna(0.0) > 0.0]
        if not pos.empty:
            avg_cost_per_h = float(
                (pos["changeover_cost_cny"] / (pos["changeover_minutes"] / 60.0)).mean()
            )
        else:
            avg_cost_per_h = 0.0
    else:
        avg_cost_per_h = 0.0
    sim_co_cost_cny = co_hours_total * avg_cost_per_h

    return {
        "actual_produced_qty": pd.DataFrame(prod_rows),
        "actual_changeover_hours": pd.DataFrame(co_rows),
        "actual_shipped_qty": pd.DataFrame(ship_rows),
        "actual_otif": pd.DataFrame(otif_rows),
        "actual_lead_time_hours": pd.DataFrame(lt_rows),
        "inv_df": inv_df,
        "sim_co_cost_cny": sim_co_cost_cny,
        "horizon_start_dt": h_start,
        "tz": tz,
        "horizon_weeks": h_weeks,
    }


def _query_sim_value(
    df: pd.DataFrame,
    period_id: str,
    site_id: str,
    sku_family: str,
    agg: Literal["sum", "mean"],
) -> float:
    if df.empty:
        return 0.0
    sub = df[df["period_id"].astype(str) == str(period_id)]
    if site_id != "ALL":
        sub = sub[sub["site_id"].astype(str) == str(site_id)]
    if sku_family != "ALL":
        sub = sub[sub["sku_family"].astype(str) == str(sku_family)]
    if sub.empty:
        return 0.0
    return float(sub["val"].mean() if agg == "mean" else sub["val"].sum())


def _query_sim_inventory(inv_df: pd.DataFrame, site_id: str, sku_family: str) -> float:
    if inv_df.empty:
        return 0.0
    sub = inv_df
    if site_id != "ALL":
        sub = sub[sub["site_id"].astype(str) == str(site_id)]
    if sku_family != "ALL":
        sub = sub[sub["sku_family"].astype(str) == str(sku_family)]
    if sub.empty:
        return 0.0
    return float(sub["expected_level"].sum())


def evaluate_fast_loop_vs_actuals(
    bundle: CaseBundle,
    fast_result: FastLoopResult,
    historical: HistoricalBaseline,
    weights: dict[str, float] | None = None,
) -> CalibrationEvaluation:
    """对比快循环仿真结果与历史真值基线。"""
    w_map = {str(k): float(v) for k, v in (weights or {}).items()}
    sim_tables = _extract_fast_loop_sim_tables(bundle, fast_result)
    pa = historical.period_actuals

    records: list[MetricErrorRecord] = []
    agg_mode_by_col: dict[str, Literal["sum", "mean"]] = {
        "actual_shipped_qty": "sum",
        "actual_produced_qty": "sum",
        "actual_changeover_hours": "sum",
        "actual_otif": "mean",
        "actual_lead_time_hours": "mean",
    }

    for col in PERIOD_METRIC_COLS:
        if col not in pa.columns:
            continue
        valid_rows = pa[pa[col].notna()]
        if valid_rows.empty:
            continue

        actual_vals: list[float] = []
        sim_vals: list[float] = []
        for _, r in valid_rows.iterrows():
            pid = str(r["period_id"])
            sid = str(r["site_id"])
            fam = str(r["sku_family"])
            actual_vals.append(float(r[col]))
            if col == "actual_avg_inventory":
                sim_vals.append(_query_sim_inventory(sim_tables["inv_df"], sid, fam))
            else:
                sim_vals.append(_query_sim_value(sim_tables[col], pid, sid, fam, agg_mode_by_col[col]))

        rec = _compute_pair_error(col, "period_series", actual_vals, sim_vals, w_map.get(col, 1.0))
        if rec is not None:
            records.append(rec)

    # 成本明细对比（对齐货币）
    if historical.cost_actuals:
        fx = _currency_scale("CNY", historical.currency, bundle.manifest.cny_per_usd)
        cb = fast_result.cost_breakdown_cny
        sim_cost_lookup = {
            "production_cost": float(cb.get("production_cost_cny", 0.0)) * fx,
            "transportation_cost": float(cb.get("transport_cost_cny", 0.0)) * fx,
            "changeover_cost": float(sim_tables["sim_co_cost_cny"]) * fx,
            "inventory_holding_cost": float(cb.get("holding_cost_cny", 0.0)) * fx,
            "total_cost": float(fast_result.summary.get("total_cost_cny", 0.0)) * fx,
        }
        for c_key in COST_METRIC_KEYS:
            if c_key not in historical.cost_actuals:
                continue
            rec = _compute_pair_error(
                c_key,
                "cost_summary",
                [float(historical.cost_actuals[c_key])],
                [sim_cost_lookup[c_key]],
                w_map.get(c_key, 1.0),
            )
            if rec is not None:
                records.append(rec)

    if not records:
        raise ValueError("历史真值与当前仿真结果之间没有任何可比较的指标列或成本项")

    total_w = sum(r.weight for r in records)
    overall_loss = sum(r.wape * r.weight for r in records) / max(total_w, 1e-9)
    diagnoses = _build_diagnoses(records, overall_loss)

    return CalibrationEvaluation(
        engine_kind="fast_loop",
        scenario_id=fast_result.scenario_id,
        currency=historical.currency,
        overall_loss=round(overall_loss, 6),
        metric_errors=records,
        diagnoses=diagnoses,
    )


def evaluate_alx_vs_actuals(
    alx_metrics: AlxScenarioMetrics,
    historical: HistoricalBaseline,
    manifest: CaseManifest | None = None,
    alx_currency: str | None = None,
    cny_per_usd: float | None = None,
    weights: dict[str, float] | None = None,
) -> CalibrationEvaluation:
    """对比 anyLogistix 导出的宏观结果（``AlxScenarioMetrics``）与历史真值基线。"""
    w_map = {str(k): float(v) for k, v in (weights or {}).items()}
    pa = historical.period_actuals
    records: list[MetricErrorRecord] = []

    if "actual_produced_qty" in pa.columns and pa["actual_produced_qty"].notna().any() and alx_metrics.total_produced_qty is not None:
        rec = _compute_pair_error(
            "actual_produced_qty",
            "aggregate",
            [float(pa["actual_produced_qty"].dropna().sum())],
            [float(alx_metrics.total_produced_qty)],
            w_map.get("actual_produced_qty", 1.0),
        )
        if rec is not None:
            records.append(rec)

    if (
        "actual_changeover_hours" in pa.columns
        and pa["actual_changeover_hours"].notna().any()
        and alx_metrics.changeover_total_hours is not None
    ):
        rec = _compute_pair_error(
            "actual_changeover_hours",
            "aggregate",
            [float(pa["actual_changeover_hours"].dropna().sum())],
            [float(alx_metrics.changeover_total_hours)],
            w_map.get("actual_changeover_hours", 1.0),
        )
        if rec is not None:
            records.append(rec)

    if "actual_otif" in pa.columns and pa["actual_otif"].notna().any() and alx_metrics.service_level_summary:
        sl_val = alx_metrics.service_level_summary.get("orders_end_mean")
        if sl_val is None:
            sl_val = alx_metrics.service_level_summary.get("mean")
        if sl_val is not None:
            # anyLogistix 若按百分比(0..100)导出，统一缩放到 [0, 1] 比例
            sl_ratio = float(sl_val) / 100.0 if float(sl_val) > 1.5 and pa["actual_otif"].max() <= 1.5 else float(sl_val)
            rec = _compute_pair_error(
                "actual_otif",
                "aggregate",
                [float(pa["actual_otif"].dropna().mean())],
                [sl_ratio],
                w_map.get("actual_otif", 1.0),
            )
            if rec is not None:
                records.append(rec)

    if (
        "actual_avg_inventory" in pa.columns
        and pa["actual_avg_inventory"].notna().any()
        and alx_metrics.inventory_summary
        and alx_metrics.inventory_summary.get("mean") is not None
    ):
        rec = _compute_pair_error(
            "actual_avg_inventory",
            "aggregate",
            [float(pa["actual_avg_inventory"].dropna().mean())],
            [float(alx_metrics.inventory_summary["mean"])],
            w_map.get("actual_avg_inventory", 1.0),
        )
        if rec is not None:
            records.append(rec)

    if historical.cost_actuals:
        src_curr = (alx_currency or (manifest.alx_export_currency if manifest else "USD")).upper()
        fx_rate = float(cny_per_usd or (manifest.cny_per_usd if manifest else 7.2))
        fx = _currency_scale(src_curr, historical.currency, fx_rate)

        alx_cost_lookup = {
            "production_cost": float(alx_metrics.pnl.get("Production Cost", 0.0)) * fx,
            "transportation_cost": float(alx_metrics.pnl.get("Transportation Cost", 0.0)) * fx,
            "changeover_cost": float(
                alx_metrics.pnl.get("Changeover Cost")
                if "Changeover Cost" in alx_metrics.pnl
                else (alx_metrics.changeover_total_cost or 0.0)
            )
            * fx,
            "inventory_holding_cost": float(alx_metrics.pnl.get("Inventory Carrying Cost", 0.0)) * fx,
            "total_cost": float(alx_metrics.total_cost or 0.0) * fx,
        }
        for c_key in COST_METRIC_KEYS:
            if c_key not in historical.cost_actuals:
                continue
            rec = _compute_pair_error(
                c_key,
                "cost_summary",
                [float(historical.cost_actuals[c_key])],
                [alx_cost_lookup[c_key]],
                w_map.get(c_key, 1.0),
            )
            if rec is not None:
                records.append(rec)

    if not records:
        raise ValueError("AlxScenarioMetrics 与历史真值之间没有任何可比较的指标项")

    total_w = sum(r.weight for r in records)
    overall_loss = sum(r.wape * r.weight for r in records) / max(total_w, 1e-9)
    diagnoses = _build_diagnoses(records, overall_loss)

    return CalibrationEvaluation(
        engine_kind="alx",
        scenario_id=alx_metrics.scenario_id,
        currency=historical.currency,
        overall_loss=round(overall_loss, 6),
        metric_errors=records,
        diagnoses=diagnoses,
    )
