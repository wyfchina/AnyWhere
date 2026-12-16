"""多场景结果对比矩阵与结构化报告生成器（轻量 SimAssist 职能）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from engine.parsers.alx_results import AlxScenarioMetrics


@dataclass(frozen=True)
class MetricDef:
    """跨引擎通用指标注册表定义。"""

    key: str
    label: str
    group: Literal["financial", "interplant", "shopfloor", "lastmile", "risk"]
    unit: str
    is_currency: bool
    better: Literal["lower", "higher", "neutral"]


METRIC_REGISTRY: tuple[MetricDef, ...] = (
    MetricDef("revenue", "销售收入", "financial", "currency", True, "higher"),
    MetricDef("total_cost", "总成本", "financial", "currency", True, "lower"),
    MetricDef("profit", "净利润", "financial", "currency", True, "higher"),
    MetricDef("procurement_cost", "采购/原料支出", "financial", "currency", True, "lower"),
    MetricDef("production_cost", "加工生产成本", "financial", "currency", True, "lower"),
    MetricDef("changeover_cost", "产线换型成本", "financial", "currency", True, "lower"),
    MetricDef("transportation_cost", "运输总成本", "financial", "currency", True, "lower"),
    MetricDef("carrying_and_facility_cost", "场地/持有/作业费用", "financial", "currency", True, "lower"),
    MetricDef("service_level_otif", "订单准时履约率 / OTIF", "interplant", "ratio", False, "higher"),
    MetricDef("service_level_product", "产品期末服务水平", "interplant", "ratio", False, "higher"),
    MetricDef("available_inventory_mean", "平均可用库存", "interplant", "pcs", False, "neutral"),
    MetricDef("safety_stock_mean", "安全库存估计均值", "interplant", "pcs", False, "neutral"),
    MetricDef("mean_lead_time_days", "平均订单提前期", "interplant", "day", False, "lower"),
    MetricDef("max_lead_time_days", "最大订单提前期", "interplant", "day", False, "lower"),
    MetricDef("on_time_fulfilled_qty", "准时交付数量", "interplant", "pcs", False, "higher"),
    MetricDef("late_fulfilled_qty", "延迟交付数量", "interplant", "pcs", False, "lower"),
    MetricDef("dropped_demand_qty", "未满足/丢单数量", "interplant", "pcs", False, "lower"),
    MetricDef("bullwhip_mean", "牛鞭效应均值", "risk", "ratio", False, "lower"),
    MetricDef("events_triggered_count", "触发风险事件数", "risk", "count", False, "neutral"),
    MetricDef("recovery_mean_days", "事件平均恢复天数", "risk", "day", False, "lower"),
    MetricDef("total_produced_qty", "完工总产量", "shopfloor", "pcs", False, "higher"),
    MetricDef("changeover_hours", "累计换型耗时", "shopfloor", "hour", False, "lower"),
    MetricDef("processing_hours", "累计加工耗时", "shopfloor", "hour", False, "neutral"),
    MetricDef("line_utilization_mean", "产线平均利用率", "shopfloor", "ratio", False, "higher"),
    MetricDef("completed_orders", "完工工单数", "shopfloor", "count", False, "higher"),
    MetricDef("pending_orders", "在制/未完工单数", "shopfloor", "count", False, "lower"),
    MetricDef("backlog_orders_count", "排队等待工单数", "shopfloor", "count", False, "lower"),
    MetricDef("max_backlog_hours", "最大工单排队等待", "shopfloor", "hour", False, "lower"),
    MetricDef("shipments_count", "末端发运车次数", "lastmile", "count", False, "neutral"),
    MetricDef("milk_runs_distance_km", "Milk Run 总里程", "lastmile", "km", False, "lower"),
    MetricDef("co2_total", "CO₂ 碳排放总量", "lastmile", "kg", False, "lower"),
)

_SCOPE_GROUPS: dict[str, set[str]] = {
    "all": {"financial", "interplant", "shopfloor", "lastmile", "risk"},
    "coupled": {"financial", "interplant", "shopfloor", "lastmile", "risk"},
    "interplant": {"financial", "interplant", "risk"},
    "shopfloor": {"shopfloor"},
    "lastmile": {"lastmile"},
}


def _fx_multiplier(from_curr: str, to_curr: str, cny_per_usd: float) -> float:
    src = (from_curr or "USD").upper()
    dst = (to_curr or "USD").upper()
    if src == dst:
        return 1.0
    rate = float(cny_per_usd) if cny_per_usd > 0 else 7.2
    if src == "USD" and dst == "CNY":
        return rate
    if src == "CNY" and dst == "USD":
        return 1.0 / rate
    return 1.0


def _extract_raw_metric_map(snap: dict[str, Any]) -> dict[str, float | None]:
    """将 ALX / L1_FAST / 未来 Simio 摘要统一投影到 METRIC_REGISTRY 键空间（缺失保持 None）。"""
    s = snap.get("summary") or snap
    pnl: dict[str, Any] = s.get("pnl") or {}
    cb: dict[str, Any] = s.get("cost_breakdown_cny") or {}
    caps: set[str] = set(snap.get("capabilities") or s.get("capabilities") or [])
    line_stats: dict[str, dict[str, Any]] = s.get("line_stats") or {}

    sl_sum = s.get("service_level_summary") or {}
    inv_sum = s.get("inventory_summary") or {}
    ss_sum = s.get("safety_stock_summary") or {}
    lt_sum = s.get("lead_time_summary") or {}
    ff_sum = s.get("fulfillment_summary") or {}
    ord_sum = s.get("orders_summary") or {}
    bw_sum = s.get("bullwhip_summary") or {}
    rec_sum = s.get("recovery_summary") or {}
    ship_sum = s.get("shipments_summary") or {}

    utils = [float(v["utilization"]) for v in line_stats.values() if v.get("utilization") is not None]
    util_mean = round(sum(utils) / len(utils), 4) if utils else None

    def _f(v: Any) -> float | None:
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    has_pnl = bool(pnl)
    has_cb = bool(cb)

    total_cost: float | None = _f(s.get("total_cost"))
    if total_cost is None:
        total_cost = _f(s.get("total_cost_cny"))
    if total_cost is None and has_pnl:
        total_cost = sum(float(v) for k, v in pnl.items() if k not in {"Revenue", "Profit"})

    carrying = None
    if has_pnl:
        carrying = (
            float(pnl.get("Facility Cost", 0.0))
            + float(pnl.get("Inventory Carrying Cost", 0.0))
            + float(pnl.get("Inbound Processing Cost", 0.0))
            + float(pnl.get("Outbound Processing Cost", 0.0))
            + float(pnl.get("Other Cost", 0.0))
        )
    elif has_cb:
        carrying = float(cb.get("holding_cost_cny", 0.0)) + float(cb.get("stockout_penalty_cny", 0.0))

    otif = _f(sl_sum.get("orders_end_mean"))
    if otif is None:
        otif = _f(s.get("otif_ratio"))
    if otif is None and ord_sum:
        otif = _f(ord_sum.get("satisfied_ratio"))

    co_hours = _f(s.get("changeover_hours"))
    if co_hours is None:
        co_hours = _f(s.get("changeover_total_hours"))
    if co_hours is None and line_stats:
        co_hours = round(sum(float(v.get("changeover_hours", 0.0)) for v in line_stats.values()), 4)

    co_cost = _f(s.get("changeover_cost"))
    if co_cost is None:
        co_cost = _f(s.get("changeover_total_cost"))
    if co_cost is None and has_pnl and "Changeover Cost" in pnl:
        co_cost = float(pnl["Changeover Cost"])

    ev_cnt = _f(s.get("events_triggered_count")) if ("events_recovery" in caps or s.get("events_triggered_count", 0) > 0) else None
    ship_cnt = _f(ship_sum.get("shipments_count")) if ship_sum else _f(s.get("total_routes"))

    return {
        "revenue": _f(pnl.get("Revenue")) if has_pnl else None,
        "total_cost": total_cost,
        "profit": _f(pnl.get("Profit")) if has_pnl else None,
        "procurement_cost": _f(pnl.get("Inventory Spend")) if has_pnl else _f(cb.get("procurement_cost_cny")),
        "production_cost": _f(pnl.get("Production Cost")) if has_pnl else _f(cb.get("production_cost_cny")),
        "changeover_cost": co_cost,
        "transportation_cost": _f(pnl.get("Transportation Cost")) if has_pnl else _f(cb.get("transport_cost_cny")),
        "carrying_and_facility_cost": carrying,
        "service_level_otif": otif,
        "service_level_product": _f(sl_sum.get("mean")) if sl_sum else None,
        "available_inventory_mean": _f(inv_sum.get("mean")) if inv_sum else None,
        "safety_stock_mean": _f(ss_sum.get("mean_units")) if ss_sum else None,
        "mean_lead_time_days": _f(lt_sum.get("mean_days")) if lt_sum else (_f(ord_sum.get("avg_actual_lead_time_days")) if ord_sum else None),
        "max_lead_time_days": _f(lt_sum.get("max_days")) if lt_sum else None,
        "on_time_fulfilled_qty": _f(ff_sum.get("on_time_qty")) if ff_sum else None,
        "late_fulfilled_qty": _f(ff_sum.get("late_qty")) if ff_sum else None,
        "dropped_demand_qty": _f(ff_sum.get("dropped_qty")) if ff_sum else None,
        "bullwhip_mean": _f(bw_sum.get("mean")) if bw_sum else _f(s.get("bullwhip_mean")),
        "events_triggered_count": ev_cnt,
        "recovery_mean_days": _f(rec_sum.get("mean_days")) if rec_sum else None,
        "total_produced_qty": _f(s.get("total_produced_qty")) if ("shopfloor_lines" in caps or s.get("total_produced_qty") is not None) else None,
        "changeover_hours": co_hours,
        "processing_hours": _f(s.get("total_processing_hours")) if s.get("total_processing_hours") is not None else None,
        "line_utilization_mean": util_mean if util_mean is not None else _f(s.get("avg_effective_cap_ratio")),
        "completed_orders": _f(s.get("production_orders_completed")) if ("shopfloor_schedule" in caps or s.get("production_orders_completed") is not None) else None,
        "pending_orders": _f(s.get("production_orders_pending")) if ("shopfloor_schedule" in caps or s.get("production_orders_pending") is not None) else None,
        "backlog_orders_count": _f(s.get("backlog_orders_count")) if ("shopfloor_schedule" in caps or s.get("backlog_orders_count") is not None) else None,
        "max_backlog_hours": _f(s.get("max_backlog_hours")) if ("shopfloor_schedule" in caps or s.get("max_backlog_hours") is not None) else None,
        "shipments_count": ship_cnt,
        "milk_runs_distance_km": _f(ship_sum.get("total_distance_km")) if ship_sum else _f(s.get("total_distance_km")),
        "co2_total": _f(s.get("co2_total")) if s.get("co2_total") is not None else _f(s.get("total_co2_kg")),
    }


def _compute_pareto_ids(
    items: list[dict[str, Any]],
    x_key: str,
    x_dir: Literal["lower", "higher"],
    y_key: str,
    y_dir: Literal["lower", "higher"],
) -> list[str]:
    """计算二维权衡的非支配帕累托前沿 run_id 列表。"""
    candidates = [
        it
        for it in items
        if it["flat_metrics"].get(x_key) is not None and it["flat_metrics"].get(y_key) is not None
    ]
    frontier: list[str] = []
    for a in candidates:
        ax = float(a["flat_metrics"][x_key])
        ay = float(a["flat_metrics"][y_key])
        dominated = False
        for b in candidates:
            if a["run_id"] == b["run_id"]:
                continue
            bx = float(b["flat_metrics"][x_key])
            by = float(b["flat_metrics"][y_key])
            x_better_eq = bx <= ax if x_dir == "lower" else bx >= ax
            y_better_eq = by <= ay if y_dir == "lower" else by >= ay
            x_strict = bx < ax if x_dir == "lower" else bx > ax
            y_strict = by < ay if y_dir == "lower" else by > ay
            if x_better_eq and y_better_eq and (x_strict or y_strict):
                dominated = True
                break
        if not dominated:
            frontier.append(str(a["run_id"]))
    return frontier


def compare_run_snapshots(
    runs: list[dict[str, Any]],
    benchmark_run_id: str | None = None,
    mode: Literal["union", "intersection"] = "union",
    scope: Literal["all", "interplant", "shopfloor", "lastmile", "coupled"] = "all",
    currency: Literal["USD", "CNY"] = "USD",
    cny_per_usd: float = 7.2,
) -> dict[str, Any]:
    """通用不定数量、跨层域多运行快照对比引擎（唯一指标汇总与Δ%真相源）。"""
    if not runs:
        raise ValueError("至少需要 1 个运行快照才能对比")

    target_curr = currency.upper()
    allowed_groups = _SCOPE_GROUPS.get(scope, _SCOPE_GROUPS["all"])
    bench_id = benchmark_run_id or str(runs[0]["run_id"])
    if not any(str(r["run_id"]) == bench_id for r in runs):
        bench_id = str(runs[0]["run_id"])

    run_converted: dict[str, dict[str, float | None]] = {}
    run_summaries: list[dict[str, Any]] = []
    for r in runs:
        rid = str(r["run_id"])
        native_curr = str(r.get("native_currency") or ("CNY" if str(r.get("backend", "")).startswith("L1") else "USD")).upper()
        fx = _fx_multiplier(native_curr, target_curr, cny_per_usd)
        raw_map = _extract_raw_metric_map(r)
        conv_map: dict[str, float | None] = {}
        for mdef in METRIC_REGISTRY:
            v = raw_map.get(mdef.key)
            if v is None:
                conv_map[mdef.key] = None
            else:
                conv_val = v * fx if mdef.is_currency else v
                conv_map[mdef.key] = round(conv_val, 4)
        run_converted[rid] = conv_map

        exported_cnt = sum(1 for v in conv_map.values() if v is not None)
        caps = sorted(set(r.get("capabilities") or []))
        run_summaries.append(
            {
                "run_id": rid,
                "scenario_id": str(r.get("scenario_id", "")),
                "backend": str(r.get("backend", "")),
                "scope": str(r.get("scope", "coupled")),
                "native_currency": native_curr,
                "capabilities": caps,
                "exported_metrics_count": exported_cnt,
                "total_registry_count": len(METRIC_REGISTRY),
                "flat_metrics": conv_map,
            }
        )

    bench_vals = run_converted[bench_id]
    rows: list[dict[str, Any]] = []
    for mdef in METRIC_REGISTRY:
        if mdef.group not in allowed_groups:
            continue
        cells: dict[str, dict[str, Any]] = {}
        avail_count = 0
        b_val = bench_vals.get(mdef.key)
        for rs in run_summaries:
            rid = rs["run_id"]
            val = run_converted[rid].get(mdef.key)
            if val is None:
                cells[rid] = {
                    "value": None,
                    "status": "NOT_EXPORTED",
                    "delta": None,
                    "delta_pct": None,
                }
            else:
                avail_count += 1
                if rid == bench_id or b_val is None:
                    delta = 0.0 if rid == bench_id else None
                    pct = 0.0 if rid == bench_id else None
                else:
                    delta = round(val - b_val, 4)
                    pct = round((delta / abs(b_val)) * 100.0, 2) if abs(b_val) > 1e-9 else None
                cells[rid] = {
                    "value": val,
                    "status": "AVAILABLE",
                    "delta": delta,
                    "delta_pct": pct,
                }

        if avail_count == 0:
            continue
        if mode == "intersection" and avail_count < len(run_summaries):
            continue

        unit_label = target_curr if mdef.is_currency else mdef.unit
        rows.append(
            {
                "metric_key": mdef.key,
                "label": mdef.label,
                "group": mdef.group,
                "unit": unit_label,
                "better": mdef.better,
                "available_runs": avail_count,
                "cells": cells,
            }
        )

    # 归一化 OTIF 辅助轴以同时支持 ALX (service_level_otif / service_level_product) 帕累托分析
    for rs in run_summaries:
        fm = rs["flat_metrics"]
        if fm.get("service_level_otif") is None and fm.get("service_level_product") is not None:
            fm["pareto_service_level"] = fm["service_level_product"]
        else:
            fm["pareto_service_level"] = fm.get("service_level_otif")

    pareto_frontier = {
        "cost_vs_service": _compute_pareto_ids(run_summaries, "total_cost", "lower", "pareto_service_level", "higher"),
        "changeover_vs_output": _compute_pareto_ids(run_summaries, "changeover_hours", "lower", "total_produced_qty", "higher"),
    }

    return {
        "benchmark_run_id": bench_id,
        "mode": mode,
        "scope": scope,
        "currency": target_curr,
        "cny_per_usd": cny_per_usd,
        "runs": run_summaries,
        "rows": rows,
        "pareto_frontier": pareto_frontier,
    }


def _extract_kpis(m: AlxScenarioMetrics) -> dict[str, Any]:
    facility_and_carrying = (
        m.pnl.get("Facility Cost", 0.0)
        + m.pnl.get("Inventory Carrying Cost", 0.0)
        + m.pnl.get("Inbound Processing Cost", 0.0)
        + m.pnl.get("Outbound Processing Cost", 0.0)
        + m.pnl.get("Other Cost", 0.0)
    )
    return {
        "scenario_id": m.scenario_id,
        "revenue": round(m.pnl.get("Revenue", 0.0), 2),
        "total_cost": round(m.total_cost, 2),
        "profit": round(m.pnl.get("Profit", 0.0), 2),
        "inventory_spend": round(m.pnl.get("Inventory Spend", 0.0), 2),
        "production_cost": round(m.pnl.get("Production Cost", 0.0), 2),
        "changeover_cost": round(m.changeover_total_cost, 2),
        "transportation_cost": round(m.pnl.get("Transportation Cost", 0.0), 2),
        "facility_and_carrying_cost": round(facility_and_carrying, 2),
        "changeover_hours": round(m.changeover_total_hours, 2),
        "processing_hours": round(m.total_processing_hours, 2),
        "total_produced_qty": round(m.total_produced_qty, 2),
        "completed_orders": m.production_orders_completed,
        "pending_orders": m.production_orders_pending,
        "backlog_orders_count": m.backlog_orders_count,
        "max_backlog_hours": round(m.max_backlog_hours, 2),
        "service_level_mean": m.service_level_summary["mean"] if m.service_level_summary else None,
        "orders_service_level": m.service_level_summary.get("orders_end_mean") if m.service_level_summary else None,
        "bullwhip_mean": m.bullwhip_summary["mean"] if m.bullwhip_summary else None,
        "events_triggered_count": m.events_triggered_count,
        "recovery_mean_days": m.recovery_summary["mean_days"] if m.recovery_summary else None,
        "co2_total": m.co2_total,
        "pnl_balanced": m.pnl_balanced,
        "monotonic_violations": m.monotonic_violations,
        "parsed_files": m.parsed_files,
        "line_stats": m.line_stats,
    }


def compare_scenarios(metrics_list: list[AlxScenarioMetrics]) -> dict[str, Any]:
    """以首个场景为基线，计算各对比场景的 KPI 绝对差值与变化率。"""
    if not metrics_list:
        raise ValueError("至少需要 1 个场景指标才能生成对比")

    items = [_extract_kpis(m) for m in metrics_list]
    baseline = items[0]
    numeric_keys = (
        "revenue",
        "total_cost",
        "profit",
        "inventory_spend",
        "production_cost",
        "changeover_cost",
        "transportation_cost",
        "facility_and_carrying_cost",
        "changeover_hours",
        "total_produced_qty",
        "backlog_orders_count",
        "max_backlog_hours",
    )
    deltas: dict[str, dict[str, dict[str, float | None]]] = {}
    for item in items[1:]:
        sid = str(item["scenario_id"])
        deltas[sid] = {}
        for k in numeric_keys:
            bval = float(baseline[k])
            cval = float(item[k])
            diff = round(cval - bval, 2)
            pct = round((diff / bval) * 100.0, 2) if abs(bval) > 1e-9 else None
            deltas[sid][k] = {"delta": diff, "delta_pct": pct}

    return {
        "baseline_id": baseline["scenario_id"],
        "scenarios": items,
        "deltas_vs_baseline": deltas,
    }


def render_comparison_markdown(comparison: dict[str, Any]) -> str:
    """将多场景对比结果渲染为平实结构化中文 Markdown 报告。"""
    scenarios: list[dict[str, Any]] = comparison["scenarios"]
    baseline_id = comparison["baseline_id"]
    deltas = comparison["deltas_vs_baseline"]

    lines = [
        "# anyLogistix 多场景实跑结果对比与对账报告",
        "",
        f"- **基准场景**：`{baseline_id}`（共纳管 **{len(scenarios)}** 个场景）",
        "",
        "## 一、核心 KPI 对比矩阵",
        "",
        "> **导读**：金额单位为导出场景所设财务单位（默认 `USD`）；`盈利闭合` 与 `时间序异常=0` 为硬性数据守恒判据。",
        "",
    ]

    header_cols = ["指标项"] + [f"`{s['scenario_id']}`" for s in scenarios]
    lines.append("| " + " | ".join(header_cols) + " |")
    lines.append("| :--- | " + " | ".join([":---:"] * len(scenarios)) + " |")

    row_defs = [
        ("销售收入", "revenue", ""),
        ("总成本", "total_cost", ""),
        ("净利润", "profit", ""),
        ("原材料采购支出", "inventory_spend", ""),
        ("加工生产成本", "production_cost", ""),
        ("产线换型成本", "changeover_cost", ""),
        ("运输总成本", "transportation_cost", ""),
        ("场地/持有/作业费用", "facility_and_carrying_cost", ""),
        ("累计换型耗时（h）", "changeover_hours", " h"),
        ("累计加工耗时（h）", "processing_hours", " h"),
        ("完工生产量（pcs）", "total_produced_qty", ""),
        ("完工 / 在制工单数", "_orders", ""),
        ("排队等待工单 / 最长等待", "_backlog", ""),
        ("产品期末平均服务水平", "service_level_mean", ""),
        ("订单期末平均服务水平", "orders_service_level", ""),
        ("牛鞭效应均值", "bullwhip_mean", ""),
        ("触发风险事件数", "_events", ""),
        ("损益闭合 / 时间序违规", "_integrity", ""),
    ]

    for label, key, suffix in row_defs:
        cells = [label]
        for s in scenarios:
            sid = str(s["scenario_id"])
            if key == "_orders":
                cells.append(f"{s['completed_orders']} / {s['pending_orders']}")
            elif key == "_backlog":
                cells.append(f"{s['backlog_orders_count']} 单 / {s['max_backlog_hours']} h")
            elif key == "_integrity":
                ok = "闭合" if s["pnl_balanced"] else "未闭合"
                cells.append(f"{ok} / {s['monotonic_violations']} 笔")
            elif key in ("service_level_mean", "orders_service_level", "bullwhip_mean"):
                val = s[key]
                cells.append("未导出" if val is None else f"{val:.4f}")
            elif key == "_events":
                cnt = s["events_triggered_count"]
                rec = s["recovery_mean_days"]
                cells.append("0 次" if not cnt else f"{cnt} 次" + (f" (均值恢复 {rec} 天)" if rec is not None else ""))
            else:
                val_str = f"{s[key]:,.2f}{suffix}"
                if sid != baseline_id and sid in deltas and key in deltas[sid]:
                    d = deltas[sid][key]
                    pct = f" ({d['delta_pct']:+.2f}%)" if d["delta_pct"] is not None else ""
                    val_str += f"<br>{d['delta']:+,.2f}{pct}"
                cells.append(val_str)
        lines.append("| " + " | ".join(cells) + " |")

    lines.extend(["", "## 二、分产线负荷与换型明细", ""])
    for s in scenarios:
        lines.append(f"### 场景 `{s['scenario_id']}`（解析文件：`{', '.join(s['parsed_files'])}`）")
        lines.append("")
        lstats: dict[str, dict[str, Any]] = s["line_stats"]
        if not lstats:
            lines.append("- 未检测到产线级明细表。")
            lines.append("")
            continue
        lines.extend(
            [
                "| 工厂 | 产线 | 完工单数 | 完工产量 | 累计排队（h） | 换型耗时（h） | 换型成本 |",
                "| :--- | :--- | :---: | :---: | :---: | :---: | :---: |",
            ]
        )
        for lid, info in lstats.items():
            lines.append(
                f"| `{info['factory']}` | `{lid}` | {info['orders']} | {info['completed_qty']:,.2f} | "
                f"{info['backlog_hours']:.2f} | {info['changeover_hours']:.2f} | {info['changeover_cost']:,.2f} |"
            )
        lines.append("")

    return "\n".join(lines)
