"""自主 DES 高级实验编排器：通用参数变化扫描、随机风险分析与 CRN 多场景并发对比。"""

from __future__ import annotations

import itertools
import time
from dataclasses import replace
from typing import Any

import numpy as np

from engine.des.compiler import compile_case_to_des_network
from engine.des.contracts import (
    DesConfig,
    DesRiskAnalysisConfig,
    DesRiskAnalysisResult,
    DesScenarioCompareResult,
    DesVariationConfig,
    DesVariationResult,
    StochasticDisruptionSpec,
)
from engine.des.runner import run_des_experiment
from engine.scenario_loader import CaseBundle

VARIATION_PARAM_CATALOG: list[dict[str, Any]] = [
    {
        "param_name": "safety_stock_multiplier",
        "label": "安全库存倍率",
        "unit": "倍",
        "kind": "float",
        "default_min": 0.5,
        "default_max": 2.0,
        "default_steps": 6,
    },
    {
        "param_name": "target_max_multiplier",
        "label": "补货上限倍率",
        "unit": "倍",
        "kind": "float",
        "default_min": 0.8,
        "default_max": 2.0,
        "default_steps": 5,
    },
    {
        "param_name": "demand_cv",
        "label": "需求波动系数",
        "unit": "CV",
        "kind": "float",
        "default_min": 0.0,
        "default_max": 0.35,
        "default_steps": 6,
    },
    {
        "param_name": "lead_time_cv",
        "label": "交期波动系数",
        "unit": "CV",
        "kind": "float",
        "default_min": 0.0,
        "default_max": 0.30,
        "default_steps": 6,
    },
    {
        "param_name": "review_period_days",
        "label": "盘点补货周期",
        "unit": "天",
        "kind": "int",
        "default_min": 0,
        "default_max": 14,
        "default_steps": 5,
    },
    {
        "param_name": "min_load_factor",
        "label": "整车最低满载率",
        "unit": "比例",
        "kind": "float",
        "default_min": 0.4,
        "default_max": 0.95,
        "default_steps": 5,
    },
    {
        "param_name": "max_consolidation_wait_hours",
        "label": "最大凑车等待时长",
        "unit": "小时",
        "kind": "float",
        "default_min": 0.0,
        "default_max": 72.0,
        "default_steps": 5,
    },
    {
        "param_name": "backorder_mode",
        "label": "缺货履约策略",
        "unit": "",
        "kind": "enum",
        "options": [
            {"value": "unlimited_backorder", "label": "无限期欠单待补"},
            {"value": "backorder_with_timeout", "label": "超时转丢单"},
            {"value": "lost_sales", "label": "立即丢单"},
        ],
    },
    {
        "param_name": "sourcing_policy",
        "label": "寻源路由策略",
        "unit": "",
        "kind": "enum",
        "options": [
            {"value": "closest", "label": "就近优先"},
            {"value": "priority", "label": "主次优先级"},
            {"value": "cheapest", "label": "最低到岸成本"},
            {"value": "split_ratio", "label": "按配额分流"},
        ],
    },
    {
        "param_name": "production_policy",
        "label": "工厂排产规则",
        "unit": "",
        "kind": "enum",
        "options": [
            {"value": "min_changeover", "label": "最小换型损失"},
            {"value": "fifo", "label": "先进先出"},
            {"value": "edd", "label": "最早交期优先"},
        ],
    },
    {
        "param_name": "consolidation_policy",
        "label": "干线合运策略",
        "unit": "",
        "kind": "enum",
        "options": [
            {"value": "ftl_lanes_only", "label": "仅整车干线合运"},
            {"value": "ftl_min_load", "label": "全干线满载合运"},
            {"value": "immediate", "label": "即时直发"},
        ],
    },
]

_PARAM_META_MAP: dict[str, dict[str, Any]] = {
    item["param_name"]: item for item in VARIATION_PARAM_CATALOG
}


def _apply_variation_overrides(
    base_cfg: DesConfig,
    combo: dict[str, Any],
    replications: int,
) -> DesConfig:
    updates: dict[str, Any] = {
        "n_replications": int(replications),
        "record_traces": False,
        "parallel_mode": "serial",
    }
    ss_mult = dict(base_cfg.safety_stock_multipliers)
    tm_mult = dict(base_cfg.target_max_multipliers)

    for pname, raw_val in combo.items():
        if pname not in _PARAM_META_MAP:
            raise ValueError(f"不支持的参数变化维度: {pname}")
        meta = _PARAM_META_MAP[pname]
        if pname == "safety_stock_multiplier":
            val = max(0.05, float(raw_val))
            ss_mult["*"] = val
            updates["safety_stock_multipliers"] = ss_mult
        elif pname == "target_max_multiplier":
            val = max(0.10, float(raw_val))
            tm_mult["*"] = val
            updates["target_max_multipliers"] = tm_mult
        elif meta["kind"] == "int":
            updates[pname] = int(round(float(raw_val)))
        elif meta["kind"] == "float":
            updates[pname] = float(raw_val)
        else:
            updates[pname] = str(raw_val)

    return base_cfg.model_copy(update=updates)


def run_parameter_variation(
    bundle: CaseBundle,
    config: DesVariationConfig,
) -> DesVariationResult:
    """运行通用 1D/2D 参数变化扫描实验（保持共同随机数并共享编译网络）。"""
    t0 = time.perf_counter()
    axes_meta: list[dict[str, Any]] = []
    axis_names: list[str] = []
    axis_values: list[list[Any]] = []
    total_combos = 1
    for ax in config.axes:
        if ax.param_name not in _PARAM_META_MAP:
            raise ValueError(f"未知参数变化字段: {ax.param_name}")
        meta = _PARAM_META_MAP[ax.param_name]
        axes_meta.append(
            {
                "param_name": ax.param_name,
                "label": meta["label"],
                "unit": meta["unit"],
                "kind": meta["kind"],
                "values": list(ax.values),
            }
        )
        axis_names.append(ax.param_name)
        axis_values.append(list(ax.values))
        total_combos *= len(ax.values)

    if total_combos > 36:
        raise ValueError(f"参数组合总数 ({total_combos}) 超过单次扫描上限 36 组，请精简步数")

    net = compile_case_to_des_network(bundle)
    points: list[dict[str, Any]] = []
    all_conserved = True

    for idx, prod_vals in enumerate(itertools.product(*axis_values), 1):
        combo = dict(zip(axis_names, prod_vals, strict=True))
        pt_cfg = _apply_variation_overrides(
            config.base_des_config,
            combo,
            replications=config.replications_per_point,
        )
        res = run_des_experiment(
            bundle,
            config=pt_cfg,
            run_id=f"VAR_{bundle.scenario_id}_{idx}",
            network=net,
        )
        if not res.conservation_audit.passed or not res.pnl_balanced:
            all_conserved = False

        label_parts = []
        for pname, pval in combo.items():
            meta = _PARAM_META_MAP[pname]
            label_parts.append(f"{meta['label']}={pval}")

        points.append(
            {
                "point_no": idx,
                "label": " · ".join(label_parts),
                "params": combo,
                "revenue_cny": round(float(res.pnl.get("Revenue", 0.0)), 2),
                "total_cost_cny": round(float(res.total_cost), 2),
                "profit_cny": round(float(res.pnl.get("Profit", 0.0)), 2),
                "carrying_cost_cny": round(float(res.pnl.get("Inventory Carrying Cost", 0.0)), 2),
                "transport_cost_cny": round(float(res.pnl.get("Transportation Cost", 0.0)), 2),
                "otif": round(float(res.service_level_summary.get("orders_end_mean", 0.0)), 4),
                "otif_p10": round(float(res.service_level_summary.get("orders_p10", 0.0)), 4),
                "otif_p90": round(float(res.service_level_summary.get("orders_p90", 0.0)), 4),
                "product_service_level": round(float(res.service_level_summary.get("mean", 0.0)), 4),
                "avg_inventory": round(float(res.inventory_summary.get("mean", 0.0)), 2),
                "total_network_inv": round(float(res.inventory_summary.get("total_network_mean", 0.0)), 2),
                "dropped_qty": round(float(res.fulfillment_summary.get("dropped_qty", 0.0)), 2),
                "changeover_hours": round(float(res.changeover_total_hours), 2),
                "mean_lead_time_days": round(float(res.lead_time_summary.get("mean_days", 0.0)), 3),
                "conserved": bool(res.conservation_audit.passed),
            }
        )

    best_profit = max(points, key=lambda p: (p["profit_cny"], p["otif"]))
    best_otif = max(points, key=lambda p: (p["otif"], p["profit_cny"]))
    lowest_cost = min(points, key=lambda p: (p["total_cost_cny"], -p["otif"]))

    return DesVariationResult(
        scenario_id=bundle.scenario_id,
        axes=axes_meta,
        n_points=len(points),
        replications_per_point=int(config.replications_per_point),
        elapsed_seconds=round(time.perf_counter() - t0, 3),
        points=points,
        best_profit_point=best_profit,
        best_otif_point=best_otif,
        lowest_cost_point=lowest_cost,
        all_conserved=all_conserved,
    )


def suggest_default_risk_specs(bundle: CaseBundle) -> dict[str, Any]:
    """根据当前场景主数据动态生成设施/线路候选及默认随机风险冲击规则（零硬编码）。"""
    sites_df = bundle.sites
    lanes_df = bundle.transport_lanes
    horizon_days = max(14, int(bundle.manifest.horizon_weeks) * 7)

    factories: list[dict[str, str]] = []
    dcs: list[dict[str, str]] = []
    suppliers: list[dict[str, str]] = []
    for _, row in sites_df.iterrows():
        stype = str(row["site_type"]).upper()
        item = {"id": str(row["site_id"]), "name": str(row.get("site_name", row["site_id"]))}
        if stype == "FACTORY":
            factories.append(item)
        elif stype == "DC":
            dcs.append(item)
        elif stype == "SUPPLIER":
            suppliers.append(item)

    lanes: list[dict[str, str]] = []
    for _, row in lanes_df.iterrows():
        lanes.append(
            {
                "id": str(row["lane_id"]),
                "name": f"{row['origin_site_id']} → {row['dest_site_id']} ({row.get('transport_mode', 'LTL')})",
            }
        )

    onset_hi = float(max(7, int(horizon_days * 0.72)))
    onset_lo = float(min(14, max(3, int(horizon_days * 0.10))))
    default_disruptions: list[dict[str, Any]] = []

    if factories:
        f0 = factories[0]
        default_disruptions.append(
            StochasticDisruptionSpec(
                spec_id="RISK_FACTORY_OUTAGE",
                name=f"产线非计划停机 ({f0['name']})",
                event_type="FacilityStateChange",
                target_id=f0["id"],
                trigger_probability=0.65,
                onset_min_day=onset_lo,
                onset_max_day=onset_hi,
                duration_min_days=3.0,
                duration_mode_days=7.0,
                duration_max_days=14.0,
            ).model_dump()
        )
    if suppliers:
        default_disruptions.append(
            StochasticDisruptionSpec(
                spec_id="RISK_SUPPLIER_DISRUPT",
                name="上游原料供应商随机断供" if factories else "上游供货商随机断供",
                event_type="FacilityStateChange",
                target_id="ALL_SUPPLIERS",
                trigger_probability=0.50,
                onset_min_day=onset_lo,
                onset_max_day=onset_hi,
                duration_min_days=4.0,
                duration_mode_days=8.0,
                duration_max_days=15.0,
            ).model_dump()
        )
    if dcs and not factories:
        default_disruptions.append(
            StochasticDisruptionSpec(
                spec_id="RISK_DC_OUTAGE",
                name=f"物流仓临时关闭 ({dcs[0]['name']})",
                event_type="FacilityStateChange",
                target_id=dcs[0]["id"],
                trigger_probability=0.55,
                onset_min_day=onset_lo,
                onset_max_day=onset_hi,
                duration_min_days=3.0,
                duration_mode_days=6.0,
                duration_max_days=10.0,
            ).model_dump()
        )
    default_disruptions.append(
        StochasticDisruptionSpec(
            spec_id="RISK_DEMAND_SURGE",
            name="突发旺季需求激增冲击 (+45%)",
            event_type="DemandCoefficient",
            target_id="ALL_DEMAND",
            trigger_probability=0.45,
            onset_min_day=onset_lo,
            onset_max_day=onset_hi,
            duration_min_days=5.0,
            duration_mode_days=10.0,
            duration_max_days=18.0,
            demand_multiplier=1.45,
        ).model_dump()
    )

    return {
        "scenario_id": bundle.scenario_id,
        "horizon_days": horizon_days,
        "targets": {
            "factories": factories,
            "dcs": dcs,
            "suppliers": suppliers,
            "lanes": lanes[:30],
        },
        "default_disruptions": default_disruptions,
    }


def _build_ttr_histogram(ttrs: list[float], triggered_flags: list[bool]) -> list[dict[str, Any]]:
    bins = [
        ("0天 (缓冲吸收)", 0.0, 0.001),
        ("1–3天", 0.001, 3.0),
        ("4–7天", 3.0, 7.0),
        ("8–14天", 7.0, 14.0),
        ("15–30天", 14.0, 30.0),
        (">30天", 30.0, float("inf")),
    ]
    hit_ttrs = [t for t, hit in zip(ttrs, triggered_flags, strict=True) if hit]
    denom = max(1, len(hit_ttrs))
    out: list[dict[str, Any]] = []
    for label, lo, hi in bins:
        cnt = sum(1 for v in hit_ttrs if (v >= lo and (v <= hi if lo == 0.0 else v <= hi)) and not (lo > 0 and v <= lo))
        out.append({"bucket": label, "count": cnt, "share_pct": round(cnt / denom * 100.0, 1)})
    return out


def _build_loss_histogram(losses: list[float]) -> list[dict[str, Any]]:
    if not losses or max(losses) <= 1.0:
        return [{"bucket": "0 元 (无损失)", "count": len(losses), "share_pct": 100.0 if losses else 0.0}]
    hi_val = max(losses)
    n_bins = 6
    step = max(1.0, hi_val / n_bins)
    out: list[dict[str, Any]] = []
    for b in range(n_bins):
        lo = b * step
        hi = (b + 1) * step if b < n_bins - 1 else hi_val + 1e-6
        cnt = sum(1 for v in losses if (v >= lo and v < hi) or (b == n_bins - 1 and v >= hi_val))
        label = f"{lo / 1000:.0f}k–{min(hi, hi_val) / 1000:.0f}k" if hi_val >= 10_000 else f"{lo:.0f}–{min(hi, hi_val):.0f}"
        out.append({"bucket": label, "count": cnt, "share_pct": round(cnt / max(1, len(losses)) * 100.0, 1)})
    return out


def run_risk_analysis(
    bundle: CaseBundle,
    config: DesRiskAnalysisConfig,
) -> DesRiskAnalysisResult:
    """运行蒙特卡洛随机风险分析（对照无冲击基线计算利润 VaR90、TTR/TTS 分布与薄弱节点排行）。"""
    t0 = time.perf_counter()
    net_full = compile_case_to_des_network(bundle)
    net_base = replace(net_full, events=())
    net_shock = net_full if config.include_scenario_events else replace(net_full, events=())

    n_reps = int(config.n_replications)
    base_cfg = config.base_des_config.model_copy(
        update={
            "n_replications": n_reps,
            "enable_disruptions": False,
            "stochastic_disruptions": [],
            "record_traces": False,
        }
    )
    shock_cfg = config.base_des_config.model_copy(
        update={
            "n_replications": n_reps,
            "enable_disruptions": True,
            "stochastic_disruptions": list(config.disruptions),
            "record_traces": True,
        }
    )

    base_res = run_des_experiment(
        bundle,
        config=base_cfg,
        run_id=f"RISK_BASE_{bundle.scenario_id}",
        network=net_base,
    )
    shock_res = run_des_experiment(
        bundle,
        config=shock_cfg,
        run_id=f"RISK_SHOCK_{bundle.scenario_id}",
        network=net_shock,
    )

    records: list[dict[str, Any]] = []
    losses: list[float] = []
    otif_drops: list[float] = []
    ttrs: list[float] = []
    ttss: list[float] = []
    hit_flags: list[bool] = []
    target_stats: dict[str, dict[str, Any]] = {}

    for b_rep, s_rep in zip(base_res.replications_summary, shock_res.replications_summary, strict=True):
        b_prof = float(b_rep.get("profit", 0.0))
        s_prof = float(s_rep.get("profit", 0.0))
        p_loss = max(0.0, round(b_prof - s_prof, 2))
        b_otif = float(b_rep.get("otif_ratio", 0.0))
        s_otif = float(s_rep.get("otif_ratio", 0.0))
        o_drop = max(0.0, round(b_otif - s_otif, 4))
        ev_cnt = int(s_rep.get("events_triggered_count", 0))
        hit = ev_cnt > 0
        ttr = float(s_rep.get("operational_ttr_days", 0.0))
        tts = float(s_rep.get("tts_days", 0.0))
        dur = float(s_rep.get("disruption_duration_days", 0.0))
        targets = list(s_rep.get("triggered_event_targets", []))

        losses.append(p_loss)
        otif_drops.append(o_drop)
        hit_flags.append(hit)
        if hit:
            ttrs.append(ttr)
            ttss.append(tts)

        for tgt in targets:
            st = target_stats.setdefault(
                tgt,
                {"target": tgt, "hits": 0, "losses": [], "ttrs": [], "otif_drops": []},
            )
            st["hits"] += 1
            st["losses"].append(p_loss)
            st["ttrs"].append(ttr)
            st["otif_drops"].append(o_drop)

        records.append(
            {
                "replication": int(s_rep["replication"]),
                "seed": int(s_rep["seed"]),
                "triggered": hit,
                "events_count": ev_cnt,
                "targets": targets,
                "disruption_duration_days": dur,
                "ttr_days": ttr,
                "tts_days": tts,
                "baseline_profit_cny": round(b_prof, 2),
                "shock_profit_cny": round(s_prof, 2),
                "profit_loss_cny": p_loss,
                "baseline_otif": round(b_otif, 4),
                "shock_otif": round(s_otif, 4),
                "otif_drop": o_drop,
                "dropped_qty": round(float(s_rep.get("dropped_qty", 0.0)), 2),
            }
        )

    hit_count = sum(1 for f in hit_flags if f)
    trigger_rate = round(hit_count / max(1, n_reps), 4)
    mean_loss = round(float(np.mean(losses)), 2) if losses else 0.0
    var90_loss = round(float(np.percentile(losses, 90)), 2) if losses else 0.0
    var95_loss = round(float(np.percentile(losses, 95)), 2) if losses else 0.0
    max_loss = round(float(np.max(losses)), 2) if losses else 0.0
    mean_otif_drop = round(float(np.mean(otif_drops)), 4) if otif_drops else 0.0
    worst_otif = round(float(min(r["shock_otif"] for r in records)), 4) if records else 1.0

    mean_ttr = round(float(np.mean(ttrs)), 2) if ttrs else 0.0
    p90_ttr = round(float(np.percentile(ttrs, 90)), 2) if ttrs else 0.0
    max_ttr = round(float(np.max(ttrs)), 2) if ttrs else 0.0
    mean_tts = round(float(np.mean(ttss)), 2) if ttss else 0.0
    min_tts = round(float(np.min(ttss)), 2) if ttss else 0.0

    base_rev = max(1.0, float(base_res.pnl.get("Revenue", 1.0)))
    base_otif_mean = float(base_res.service_level_summary.get("orders_end_mean", 1.0))
    shock_otif_mean = float(shock_res.service_level_summary.get("orders_end_mean", 1.0))
    otif_retention = min(1.0, shock_otif_mean / max(1e-6, base_otif_mean))
    loss_ratio = min(1.0, var90_loss / base_rev)
    resilience_score = round(max(0.0, min(100.0, 100.0 * (0.65 * otif_retention + 0.35 * (1.0 - loss_ratio)))), 1)

    vulnerability_rows: list[dict[str, Any]] = []
    for st in target_stats.values():
        vulnerability_rows.append(
            {
                "target": st["target"],
                "hit_count": st["hits"],
                "hit_rate": round(st["hits"] / max(1, n_reps), 4),
                "mean_profit_loss_cny": round(float(np.mean(st["losses"])), 2),
                "max_profit_loss_cny": round(float(np.max(st["losses"])), 2),
                "mean_ttr_days": round(float(np.mean(st["ttrs"])), 2),
                "mean_otif_drop": round(float(np.mean(st["otif_drops"])), 4),
            }
        )
    vulnerability_rows.sort(key=lambda x: (-x["mean_profit_loss_cny"], -x["hit_count"]))

    base_otif_curve = [
        {"day_no": p["day_no"], "mean": p["mean"]}
        for p in base_res.replication_bands.get("target_service_level", [])
    ]
    base_profit_curve = [
        {"day_no": p["day_no"], "mean": p["mean"]}
        for p in base_res.replication_bands.get("profit", [])
    ]

    return DesRiskAnalysisResult(
        scenario_id=bundle.scenario_id,
        n_replications=n_reps,
        elapsed_seconds=round(time.perf_counter() - t0, 3),
        baseline_summary={
            "revenue_cny": round(float(base_res.pnl.get("Revenue", 0.0)), 2),
            "total_cost_cny": round(float(base_res.total_cost), 2),
            "profit_cny": round(float(base_res.pnl.get("Profit", 0.0)), 2),
            "otif": round(base_otif_mean, 4),
            "avg_inventory": round(float(base_res.inventory_summary.get("mean", 0.0)), 2),
        },
        shock_summary={
            "revenue_cny": round(float(shock_res.pnl.get("Revenue", 0.0)), 2),
            "total_cost_cny": round(float(shock_res.total_cost), 2),
            "profit_cny": round(float(shock_res.pnl.get("Profit", 0.0)), 2),
            "otif": round(shock_otif_mean, 4),
            "otif_p10": round(float(shock_res.service_level_summary.get("orders_p10", 0.0)), 4),
            "avg_inventory": round(float(shock_res.inventory_summary.get("mean", 0.0)), 2),
            "dropped_qty": round(float(shock_res.fulfillment_summary.get("dropped_qty", 0.0)), 2),
        },
        risk_kpis={
            "trigger_count": hit_count,
            "trigger_rate": trigger_rate,
            "mean_profit_loss_cny": mean_loss,
            "profit_at_risk_p90_cny": var90_loss,
            "profit_at_risk_p95_cny": var95_loss,
            "max_profit_loss_cny": max_loss,
            "mean_otif_drop": mean_otif_drop,
            "worst_otif": worst_otif,
            "mean_ttr_days": mean_ttr,
            "p90_ttr_days": p90_ttr,
            "max_ttr_days": max_ttr,
            "alx_ttr_mean_days": round(float(shock_res.recovery_summary.get("alx_ttr_mean_days", 0.0)), 3),
            "alx_ttr_p90_days": round(float(shock_res.recovery_summary.get("alx_ttr_p90_days", 0.0)), 3),
            "mean_tts_days": mean_tts,
            "min_tts_days": min_tts,
            "resilience_score": resilience_score,
        },
        ttr_histogram=_build_ttr_histogram([r["ttr_days"] for r in records], hit_flags),
        profit_loss_histogram=_build_loss_histogram(losses),
        target_vulnerability=vulnerability_rows,
        shock_bands=shock_res.replication_bands,
        baseline_otif_curve=base_otif_curve,
        baseline_profit_curve=base_profit_curve,
        replication_records=records,
        shock_experiment_result=shock_res,
        conservation_audit=shock_res.conservation_audit,
    )


def run_scenario_comparison(
    project_id: str,
    bundles: list[CaseBundle],
    config: DesConfig,
) -> DesScenarioCompareResult:
    """使用相同随机数种子（CRN）并行批量运行多个情景并输出横向对比表。"""
    if len(bundles) < 2:
        raise ValueError("多场景对比实验至少需要选择 2 个场景")

    t0 = time.perf_counter()
    results_by_sc: dict[str, Any] = {}
    bands_by_sc: dict[str, dict[str, list[dict[str, float]]]] = {}
    all_conserved = True

    cmp_cfg = config.model_copy(update={"record_traces": True})
    for b in bundles:
        res = run_des_experiment(b, config=cmp_cfg)
        results_by_sc[b.scenario_id] = res
        bands_by_sc[b.scenario_id] = {
            "target_service_level": res.replication_bands.get("target_service_level", []),
            "profit": res.replication_bands.get("profit", []),
            "total_cost": res.replication_bands.get("total_cost", []),
            "available_inventory": res.replication_bands.get("available_inventory", []),
        }
        if not res.conservation_audit.passed or not res.pnl_balanced:
            all_conserved = False

    base_bundle = bundles[0]
    base_res = results_by_sc[base_bundle.scenario_id]
    base_cost = float(base_res.total_cost)
    base_prof = float(base_res.pnl.get("Profit", 0.0))
    base_otif = float(base_res.service_level_summary.get("orders_end_mean", 0.0))
    base_inv = float(base_res.inventory_summary.get("mean", 0.0))

    rows: list[dict[str, Any]] = []
    for b in bundles:
        r = results_by_sc[b.scenario_id]
        cost_v = float(r.total_cost)
        prof_v = float(r.pnl.get("Profit", 0.0))
        otif_v = float(r.service_level_summary.get("orders_end_mean", 0.0))
        inv_v = float(r.inventory_summary.get("mean", 0.0))
        rows.append(
            {
                "scenario_id": b.scenario_id,
                "label": b.scenario_id,
                "is_baseline": b.scenario_id == base_bundle.scenario_id,
                "revenue_cny": round(float(r.pnl.get("Revenue", 0.0)), 2),
                "total_cost_cny": round(cost_v, 2),
                "profit_cny": round(prof_v, 2),
                "cost_delta_cny": round(cost_v - base_cost, 2),
                "cost_delta_pct": round((cost_v - base_cost) / max(1.0, abs(base_cost)) * 100.0, 2),
                "profit_delta_cny": round(prof_v - base_prof, 2),
                "otif": round(otif_v, 4),
                "otif_p10": round(float(r.service_level_summary.get("orders_p10", 0.0)), 4),
                "otif_delta": round(otif_v - base_otif, 4),
                "avg_inventory": round(inv_v, 2),
                "inv_delta": round(inv_v - base_inv, 2),
                "total_network_inv": round(float(r.inventory_summary.get("total_network_mean", 0.0)), 2),
                "carrying_cost_cny": round(float(r.pnl.get("Inventory Carrying Cost", 0.0)), 2),
                "transport_cost_cny": round(float(r.pnl.get("Transportation Cost", 0.0)), 2),
                "facility_cost_cny": round(float(r.pnl.get("Facility Cost", 0.0)), 2),
                "changeover_hours": round(float(r.changeover_total_hours), 2),
                "dropped_qty": round(float(r.fulfillment_summary.get("dropped_qty", 0.0)), 2),
                "mean_lead_time_days": round(float(r.lead_time_summary.get("mean_days", 0.0)), 3),
                "conserved": bool(r.conservation_audit.passed),
                "elapsed_seconds": r.elapsed_seconds,
            }
        )

    return DesScenarioCompareResult(
        project_id=project_id,
        baseline_scenario_id=base_bundle.scenario_id,
        n_replications=int(config.n_replications),
        elapsed_seconds=round(time.perf_counter() - t0, 3),
        rows=rows,
        bands_by_scenario=bands_by_sc,
        all_conserved=all_conserved,
        results_by_scenario=results_by_sc,
    )
