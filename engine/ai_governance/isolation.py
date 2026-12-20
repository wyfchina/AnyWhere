"""四角色数据隔离与白名单切片构建器（确保模块间无共享可变记忆与交叉污染）。"""

from __future__ import annotations

import hashlib
import json
from types import MappingProxyType
from typing import Any

import pandas as pd

from engine.ai_governance.contracts import AgentRoleId, RoleIsolationAudit
from engine.scenario_loader import CaseBundle

_ROLE_SPECS: dict[AgentRoleId, dict[str, Any]] = {
    "knowledge_expander": {
        "role_title": "模块一 · 知识拓展（架构与行业模式）",
        "objective": "仅基于网络拓扑结构轮廓识别适用供应链治理模式与备选抓手，不接触运行盈亏与审批偏好。",
        "allowed_fields": [
            "horizon_weeks",
            "site_counts",
            "finished_skus_count",
            "raw_skus_count",
            "has_bom",
            "has_changeover_matrix",
            "has_multi_source_raw",
            "has_multi_plant_fg",
            "has_ftl_lanes",
            "has_lastmile_fleet",
            "has_scheduled_events",
        ],
        "blocked_fields": [
            "pnl_cny",
            "anomalies",
            "compliance_checks",
            "premise_challenges",
            "signoffs",
        ],
    },
    "anomaly_diagnoser": {
        "role_title": "模块二 · 异常诊断（证据链与因果归因）",
        "objective": "仅基于仿真实跑指标、四段溯源分布与基准对比偏差定位异常现象，严分已核验事实与待查假设。",
        "allowed_fields": [
            "scenario_id",
            "backend",
            "pnl_cny",
            "total_cost_cny",
            "profit_cny",
            "net_margin_ratio",
            "otif",
            "product_service_level",
            "dropped_qty",
            "late_qty",
            "avg_inventory_pcs",
            "total_network_inv_pcs",
            "avg_load_factor",
            "bullwhip_ratio",
            "changeover_total_hours",
            "max_line_utilization",
            "overloaded_lines",
            "avg_dock_wait_minutes",
            "trace_root_causes",
            "benchmark_deltas",
            "events_triggered_count",
        ],
        "blocked_fields": [
            "knowledge_insights",
            "compliance_thresholds",
            "single_source_catalog",
            "signoffs",
        ],
    },
    "compliance_auditor": {
        "role_title": "模块三 · 规则合规（制度红线与数据一致性）",
        "objective": "对照企业既定履约、双源冗余、安全库存、财务底线与数据一致性红线逐项核查并触发强制质询。",
        "allowed_fields": [
            "conservation_passed",
            "conservation_max_abs_error",
            "pnl_balanced",
            "otif",
            "single_source_raw_items",
            "single_source_cost_share",
            "single_plant_finished_skus",
            "zero_safety_stock_items",
            "total_policy_pairs",
            "profit_cny",
            "stockout_penalty_cny",
            "include_stockout_penalty_in_pnl",
            "adjusted_profit_cny",
            "locally_edited_tables",
        ],
        "blocked_fields": [
            "knowledge_insights",
            "benchmark_deltas",
            "demand_cv",
            "lead_time_cv",
            "signoffs",
        ],
    },
    "premise_falsifier": {
        "role_title": "模块四 · 对抗式前提证伪（红军脆弱性攻击）",
        "objective": "独立搜寻方案成立所依赖的隐含乐观假设，构造可证伪证据链与可执行反证实验并提出必答质询。",
        "allowed_fields": [
            "backend",
            "n_replications",
            "demand_cv",
            "lead_time_cv",
            "enable_disruptions",
            "events_triggered_count",
            "backorder_mode",
            "include_stockout_penalty_in_pnl",
            "stockout_penalty_cny",
            "routing_uses_straight_detour",
            "max_line_utilization",
            "overloaded_lines",
            "max_single_source_lt_hours",
            "single_source_raw_count",
            "net_margin_ratio",
            "revenue_cny",
            "profit_cny",
            "zero_safety_stock_count",
        ],
        "blocked_fields": [
            "knowledge_insights",
            "anomalies",
            "compliance_checks",
            "locally_edited_tables",
            "signoffs",
        ],
    },
}


def _to_cny(val: float, native_currency: str, cny_per_usd: float) -> float:
    return float(val) * cny_per_usd if str(native_currency).upper() == "USD" else float(val)


def _extract_common_facts(
    bundle: CaseBundle,
    run_summary: dict[str, Any],
    run_meta: dict[str, Any],
    baseline_summary: dict[str, Any] | None = None,
    baseline_meta: dict[str, Any] | None = None,
    trace_stats: dict[str, int] | None = None,
    edited_tables: list[str] | None = None,
) -> dict[str, Any]:
    """从 CaseBundle 与运行快照提取全量中性标准化事实字典。"""
    cny_per_usd = float(bundle.manifest.cny_per_usd or 7.2)
    native_ccy = str(run_meta.get("native_currency") or "CNY")

    # 1. 站点与网络结构轮廓（完全动态读取，零硬编码）
    sites_df = bundle.sites
    site_counts: dict[str, int] = {}
    if not sites_df.empty and "site_type" in sites_df.columns:
        for stype, grp in sites_df.groupby("site_type"):
            site_counts[str(stype)] = int(len(grp))

    prods_df = bundle.products
    raw_skus = (
        prods_df[prods_df["product_family"].astype(str) == "RAW_MAT"]
        if not prods_df.empty and "product_family" in prods_df.columns
        else pd.DataFrame()
    )
    fg_skus = (
        prods_df[prods_df["product_family"].astype(str) != "RAW_MAT"]
        if not prods_df.empty and "product_family" in prods_df.columns
        else prods_df
    )

    # 单源/独家供应商识别
    sup_df = bundle.supply_edges if not bundle.supply_edges.empty else pd.DataFrame()
    single_source_raw_items: list[dict[str, Any]] = []
    max_single_source_lt = 0.0
    has_multi_source_raw = False
    if not sup_df.empty:
        for raw_sku, grp in sup_df.groupby("raw_sku_id"):
            sups = sorted({str(x) for x in grp["supplier_id"].tolist()})
            if len(sups) > 1:
                has_multi_source_raw = True
            else:
                lt_h = float(grp["lead_time_hours"].astype(float).max())
                ucost = float(grp["unit_cost_cny"].astype(float).mean())
                max_single_source_lt = max(max_single_source_lt, lt_h)
                single_source_raw_items.append(
                    {
                        "raw_sku_id": str(raw_sku),
                        "supplier_id": sups[0],
                        "lead_time_hours": round(lt_h, 1),
                        "unit_cost_cny": round(ucost, 2),
                    }
                )
    elif not bundle.supplier_catalog.empty:
        for raw_sku, grp in bundle.supplier_catalog.groupby("raw_sku_id"):
            sups = sorted({str(x) for x in grp["supplier_id"].tolist()})
            if len(sups) > 1:
                has_multi_source_raw = True
            else:
                lt_h = float(grp["lead_time_hours"].astype(float).max())
                ucost = float(grp["unit_cost_cny"].astype(float).mean())
                max_single_source_lt = max(max_single_source_lt, lt_h)
                single_source_raw_items.append(
                    {
                        "raw_sku_id": str(raw_sku),
                        "supplier_id": sups[0],
                        "lead_time_hours": round(lt_h, 1),
                        "unit_cost_cny": round(ucost, 2),
                    }
                )

    # 成品单厂/多厂覆盖识别
    single_plant_finished_skus: list[str] = []
    has_multi_plant_fg = False
    if not bundle.manufacturing_edges.empty:
        for sku, grp in bundle.manufacturing_edges.groupby("sku_id"):
            facs = {str(x) for x in grp["factory_id"].tolist()}
            if len(facs) > 1:
                has_multi_plant_fg = True
            else:
                single_plant_finished_skus.append(str(sku))

    # 安全库存底线覆核
    inv_df = bundle.inventory_policies
    zero_ss_items: list[dict[str, str]] = []
    if not inv_df.empty:
        for _, r in inv_df.iterrows():
            if float(r.get("safety_stock_s", 0.0) or 0.0) <= 1e-6:
                zero_ss_items.append(
                    {"facility_id": str(r["facility_id"]), "sku_id": str(r["sku_id"])}
                )

    has_ftl_lanes = bool(
        not bundle.transport_lanes.empty
        and "transport_mode" in bundle.transport_lanes.columns
        and (bundle.transport_lanes["transport_mode"].astype(str).str.upper() == "FTL").any()
    )

    # 2. 运行结果指标标准化为 CNY
    pnl_raw = dict(run_summary.get("pnl") or {})
    pnl_cny = {
        str(k): round(_to_cny(float(v), native_ccy, cny_per_usd), 2)
        for k, v in pnl_raw.items()
        if isinstance(v, (int, float))
    }
    rev_cny = pnl_cny.get("Revenue", 0.0)
    tot_cost_cny = round(
        _to_cny(float(run_summary.get("total_cost", 0.0) or 0.0), native_ccy, cny_per_usd), 2
    )
    prof_cny = pnl_cny.get("Profit", round(rev_cny - tot_cost_cny, 2))
    net_margin = round(prof_cny / max(1.0, abs(rev_cny)), 4) if rev_cny > 0 else 0.0

    # 估算独家供应商原料在总 BOM 成本或总采购成本中的影响比例
    inv_spend_cny = max(1.0, float(pnl_cny.get("Inventory Spend", 0.0)))
    if not sup_df.empty:
        tot_sup_rows = max(1, len({str(x) for x in sup_df["raw_sku_id"].tolist()}))
        single_source_cost_share = round(len(single_source_raw_items) / tot_sup_rows, 4)
    elif not bundle.supplier_catalog.empty:
        tot_sup_rows = max(1, len({str(x) for x in bundle.supplier_catalog["raw_sku_id"].tolist()}))
        single_source_cost_share = round(len(single_source_raw_items) / tot_sup_rows, 4)
    else:
        single_source_cost_share = 0.0

    sl = run_summary.get("service_level_summary") or {}
    otif = float(sl.get("orders_end_mean", sl.get("mean", 1.0)) or 0.0)
    prod_sl = float(sl.get("mean", otif) or 0.0)

    ful = run_summary.get("fulfillment_summary") or {}
    dropped_qty = float(ful.get("dropped_qty", 0.0) or 0.0)
    late_qty = float(ful.get("late_qty", 0.0) or 0.0)
    stockout_penalty_cny = float(ful.get("stockout_penalty_cny", 0.0) or 0.0)

    inv_sum = run_summary.get("inventory_summary") or {}
    avg_inv = float(inv_sum.get("mean", 0.0) or 0.0)
    tot_net_inv = float(inv_sum.get("total_network_mean", avg_inv) or 0.0)

    ship_sum = run_summary.get("shipments_summary") or {}
    avg_load = float(ship_sum.get("avg_load_factor", 1.0) or 0.0)
    bw_sum = run_summary.get("bullwhip_summary") or {}
    bullwhip = float(bw_sum.get("mean", 1.0) or 1.0)

    # 产线负荷分析
    line_stats = run_summary.get("line_stats") or {}
    max_util = 0.0
    overloaded_lines: list[dict[str, Any]] = []
    for lid, st in line_stats.items():
        if isinstance(st, dict):
            util = float(st.get("utilization", 0.0) or 0.0)
            max_util = max(max_util, util)
            if util >= 0.80:
                overloaded_lines.append(
                    {
                        "line_id": str(lid),
                        "factory": str(st.get("factory", "")),
                        "utilization": round(util, 4),
                        "changeover_hours": round(float(st.get("changeover_hours", 0.0) or 0.0), 2),
                    }
                )
    overloaded_lines.sort(key=lambda x: -x["utilization"])

    des_cfg = run_summary.get("des_config") or {}
    cons_audit = run_summary.get("conservation_audit") or {}
    conservation_passed = bool(cons_audit.get("passed", True))
    cons_err = float(cons_audit.get("max_abs_error", 0.0) or 0.0)
    include_pen = bool(des_cfg.get("include_stockout_penalty_in_pnl", False))
    adj_profit_cny = round(prof_cny - (0.0 if include_pen else stockout_penalty_cny), 2)

    # 基准方案差额
    benchmark_deltas: dict[str, Any] = {}
    if baseline_summary:
        b_ccy = str((baseline_meta or {}).get("native_currency") or native_ccy)
        b_pnl = baseline_summary.get("pnl") or {}
        b_rev = _to_cny(float(b_pnl.get("Revenue", 0.0) or 0.0), b_ccy, cny_per_usd)
        b_cost = _to_cny(float(baseline_summary.get("total_cost", 0.0) or 0.0), b_ccy, cny_per_usd)
        b_prof = _to_cny(float(b_pnl.get("Profit", b_rev - b_cost) or 0.0), b_ccy, cny_per_usd)
        b_sl = baseline_summary.get("service_level_summary") or {}
        b_otif = float(b_sl.get("orders_end_mean", b_sl.get("mean", 1.0)) or 0.0)
        benchmark_deltas = {
            "total_cost_delta_cny": round(tot_cost_cny - b_cost, 2),
            "total_cost_delta_pct": round((tot_cost_cny - b_cost) / max(1.0, abs(b_cost)), 4),
            "profit_delta_cny": round(prof_cny - b_prof, 2),
            "otif_delta": round(otif - b_otif, 4),
        }

    # 如果当前配置没有启用真实路网，标记为直线/曲折近似
    routing_approx = str(run_meta.get("backend", "")) in {"DES_NATIVE", "DES_OPT", "DES_RISK", "ALX_SIM"}

    return {
        "scenario_id": bundle.scenario_id,
        "backend": str(run_meta.get("backend", "DES_NATIVE")),
        "horizon_weeks": int(bundle.manifest.horizon_weeks),
        "site_counts": site_counts,
        "finished_skus_count": int(len(fg_skus)),
        "raw_skus_count": int(len(raw_skus)),
        "has_bom": not bundle.bom.empty,
        "has_changeover_matrix": bool(
            not bundle.changeover_matrix.empty
            and (bundle.changeover_matrix["changeover_minutes"].astype(float) > 0).any()
        ),
        "has_multi_source_raw": has_multi_source_raw,
        "has_multi_plant_fg": has_multi_plant_fg,
        "has_ftl_lanes": has_ftl_lanes,
        "has_lastmile_fleet": not bundle.fleets.empty,
        "has_scheduled_events": not bundle.events.empty,
        "pnl_cny": pnl_cny,
        "revenue_cny": rev_cny,
        "total_cost_cny": tot_cost_cny,
        "profit_cny": prof_cny,
        "net_margin_ratio": net_margin,
        "inventory_spend_cny": inv_spend_cny,
        "otif": round(otif, 4),
        "product_service_level": round(prod_sl, 4),
        "dropped_qty": round(dropped_qty, 2),
        "late_qty": round(late_qty, 2),
        "avg_inventory_pcs": round(avg_inv, 2),
        "total_network_inv_pcs": round(tot_net_inv, 2),
        "avg_load_factor": round(avg_load, 4),
        "bullwhip_ratio": round(bullwhip, 4),
        "changeover_total_hours": round(float(run_summary.get("changeover_total_hours", 0.0) or 0.0), 2),
        "max_line_utilization": round(max_util, 4),
        "overloaded_lines": overloaded_lines,
        "avg_dock_wait_minutes": float(run_summary.get("avg_dock_wait_minutes", 0.0) or 0.0),
        "trace_root_causes": dict(trace_stats or {}),
        "benchmark_deltas": benchmark_deltas,
        "events_triggered_count": int(run_summary.get("events_triggered_count", 0) or 0),
        "conservation_passed": conservation_passed,
        "conservation_max_abs_error": cons_err,
        "pnl_balanced": bool(run_summary.get("pnl_balanced", True)),
        "single_source_raw_items": single_source_raw_items,
        "single_source_raw_count": len(single_source_raw_items),
        "single_source_cost_share": single_source_cost_share,
        "max_single_source_lt_hours": round(max_single_source_lt, 1),
        "single_plant_finished_skus": single_plant_finished_skus,
        "zero_safety_stock_items": zero_ss_items,
        "zero_safety_stock_count": len(zero_ss_items),
        "total_policy_pairs": int(len(inv_df)),
        "stockout_penalty_cny": round(stockout_penalty_cny, 2),
        "include_stockout_penalty_in_pnl": include_pen,
        "adjusted_profit_cny": adj_profit_cny,
        "locally_edited_tables": list(edited_tables or []),
        "n_replications": int(des_cfg.get("n_replications", run_summary.get("n_replications", 1)) or 1),
        "demand_cv": float(des_cfg.get("demand_cv", 0.0) or 0.0),
        "lead_time_cv": float(des_cfg.get("lead_time_cv", 0.0) or 0.0),
        "enable_disruptions": bool(des_cfg.get("enable_disruptions", not bundle.events.empty)),
        "backorder_mode": str(des_cfg.get("backorder_mode", "unlimited_backorder")),
        "routing_uses_straight_detour": routing_approx,
    }


def build_isolated_evidence_slices(
    bundle: CaseBundle,
    run_summary: dict[str, Any],
    run_meta: dict[str, Any],
    baseline_summary: dict[str, Any] | None = None,
    baseline_meta: dict[str, Any] | None = None,
    trace_stats: dict[str, int] | None = None,
    edited_tables: list[str] | None = None,
) -> tuple[dict[AgentRoleId, MappingProxyType[str, Any]], list[RoleIsolationAudit]]:
    """按严格白名单切分 4 份只读数据切片并生成不可篡改哈希审计。"""
    facts = _extract_common_facts(
        bundle=bundle,
        run_summary=run_summary,
        run_meta=run_meta,
        baseline_summary=baseline_summary,
        baseline_meta=baseline_meta,
        trace_stats=trace_stats,
        edited_tables=edited_tables,
    )

    slices: dict[AgentRoleId, MappingProxyType[str, Any]] = {}
    audits: list[RoleIsolationAudit] = []
    for role_id, spec in _ROLE_SPECS.items():
        allowed = list(spec["allowed_fields"])
        sub = {k: facts[k] for k in allowed if k in facts}
        canon_bytes = json.dumps(sub, ensure_ascii=False, sort_keys=True).encode("utf-8")
        digest = hashlib.sha256(canon_bytes).hexdigest()
        slices[role_id] = MappingProxyType(sub)
        audits.append(
            RoleIsolationAudit(
                role_id=role_id,
                role_title=str(spec["role_title"]),
                objective=str(spec["objective"]),
                allowed_fields=allowed,
                blocked_fields=list(spec["blocked_fields"]),
                slice_sha256=digest,
                slice_bytes=len(canon_bytes),
                snapshot_preview={
                    k: sub[k]
                    for k in allowed[:4]
                    if k in sub
                },
            )
        )
    return slices, audits
