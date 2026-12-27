"""Phase 4 / 4.3：高管决策简报构建与导出（结构化 JSON + HTML 简报 + Excel 核对包）。

零 DDL、零求解：本模块只消费 4.1-1 缺口报告（``FinancialGapReport.as_dict()``）、4.2-2 方案
财务载荷、4.2-3 假设台账留痕与 4.3 分权质询报告包，**不重新计算任何业务数值**，也不改写
``kpi_publishable`` / ``gap_publishable``。

呈现原则：

* 前台用通俗中文业务语言；工程细节（job_id / 哈希 / 原始口径说明）一律折叠进附表；
* 双门禁严格分离呈现：``kpi_publishable`` / ``kpi_gate_reason`` 与 ``gap_publishable`` /
  ``gap_gate_reason`` 各自独立标识，**绝不静默美化**不可发布结果；
* 行动建议与方案推荐均来自确定性规则（4.1-1 ``actions`` + 本模块排序规则），不含 AI 判断。
"""

from __future__ import annotations

import html
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import openpyxl

BRIEF_VERSION = "4.3.0"

_STATUS_TEXT: dict[str, str] = {
    "ON_TRACK": "达标",
    "AT_RISK": "有风险",
    "GAP_EXCEEDED": "未达标",
    "UNKNOWN": "无法判定",
    "INCOMPLETE": "口径不全，待补证",
}

_JUDGE_STATE_TEXT: dict[str, str] = {
    "NOT_TARGETED": "未设目标",
    "JUDGED": "已判定",
    "DATA_MISSING": "已设目标但缺实际值，待补口径",
    "CALIBER_GAP": "已设目标但口径残缺，待补证",
}

_METRIC_LABELS: dict[str, str] = {
    "revenue_cny": "收入",
    "gross_profit_cny": "毛利",
    "working_capital_cny": "库存资金占用",
    "otif_ratio": "准时交付率（OTIF）",
}

_ASSUMPTION_TYPE_LABELS: dict[str, str] = {
    "RAW_MATERIAL_PRICE": "原材料价格",
    "DEMAND_CHANGE": "需求增减",
    "TARIFF_RATE": "关税税率",
    "CANDIDATE_SITE_STATE": "候选站点取舍",
    "WACC_ANNUAL_RATE": "库存资金成本",
    "OBJECTIVE_MODE": "经营目标模式",
}

_COMPLIANCE_STATUS_TEXT: dict[str, str] = {
    "PASS": "通过",
    "WARN": "提醒",
    "CHALLENGE": "必答质询",
}

_SEVERITY_TEXT: dict[str, str] = {
    "CRITICAL": "严重",
    "HIGH": "高",
    "MEDIUM": "中",
    "LOW": "低",
}


class ExecutiveBriefError(ValueError):
    """简报构建的显式 fail-closed 错误。"""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(f"ERROR[{error_code}]：{message}")
        self.error_code = error_code
        self.message = message

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.error_code, "message": self.message}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _money(value: float | None) -> str:
    return "无口径" if value is None else f"¥{value:,.0f}"


def _waterfall_total_text(value: float | None) -> str:
    """可加段合计展示：``None``（无任何可加段 / 无毛利口径）一律显示为「无法计算」，绝不显示 ¥0。"""
    return "缺少毛利口径，无法计算" if value is None else f"¥{value:,.0f}"


def _pct(value: float | None) -> str:
    return "无口径" if value is None else f"{value * 100:.2f}%"


def _days(value: float | None) -> str:
    return "无口径" if value is None else f"{value:.1f} 天"


def _gate_block(flag: Any, reason: Any) -> dict[str, Any]:
    """门禁徽标：``True`` 可发布 / ``False`` 不可发布 / ``None`` 未判定（绝不美化）。"""
    text_reason = str(reason or "").strip()
    if flag is True:
        state, text, badge = "PUBLISHABLE", "可发布", "通过"
    elif flag is False:
        state, text, badge = "BLOCKED", "不可发布", "阻断"
    else:
        state, text, badge = "UNDECIDED", "未判定", "待判定"
    return {
        "state": state,
        "text": text,
        "badge": badge,
        "blocking": state != "PUBLISHABLE",
        "reason": text_reason or ("门禁未提供原因" if state != "PUBLISHABLE" else ""),
    }


def _assumption_summary(block: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(block, Mapping):
        return {
            "registered": False,
            "headline": "未登记商业假设台账",
            "confirmed": False,
            "confirmed_text": "未确认",
            "assumption_set_id": None,
            "version_hash": None,
            "applied_count": 0,
            "items": [],
            "merge_conflict_count": 0,
        }
    applied = [item for item in (block.get("applied_assumptions") or []) if isinstance(item, Mapping)]
    conflicts = [item for item in (block.get("merge_conflicts") or []) if isinstance(item, Mapping)]
    confirmed = bool(block.get("confirmed"))
    items: list[dict[str, Any]] = []
    for item in applied:
        atype = str(item.get("assumption_type") or "")
        items.append(
            {
                "type": atype,
                "type_text": _ASSUMPTION_TYPE_LABELS.get(atype, atype or "未标注类型"),
                "scope": str(item.get("scope") or ""),
                "target_id": str(item.get("target_id") or ""),
                "field": str(item.get("field") or ""),
                "value": item.get("value"),
                "value_text": _assumption_value_text(item.get("value")),
                "effect": str(item.get("effect") or ""),
                "source_table": str(item.get("source_table") or ""),
                "note": str(item.get("note") or ""),
            }
        )
    name = str(block.get("name") or "")
    return {
        "registered": True,
        "name": name,
        "headline": (
            f"商业假设台账「{name or '未命名'}」"
            + ("（已确认）" if confirmed else "（未确认·草稿态）")
        ),
        "confirmed": confirmed,
        "confirmed_text": "已确认" if confirmed else "未确认（草稿态）",
        "assumption_set_id": block.get("assumption_set_id"),
        "version_hash": block.get("version_hash"),
        "applied_count": len(items),
        "items": items,
        "merge_conflict_count": len(conflicts),
    }


def _assumption_value_text(value: Any) -> str:
    if value is None:
        return "无取值"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return f"{float(value):,.4f}".rstrip("0").rstrip(".")
    if isinstance(value, Mapping):
        return "；".join(f"{key}={_assumption_value_text(val)}" for key, val in sorted(value.items()))
    if isinstance(value, (list, tuple)):
        return "、".join(str(item) for item in value)
    return str(value)


def _waterfall(card: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for segment in card.get("waterfall") or []:
        if not isinstance(segment, Mapping):
            continue
        additive = bool(segment.get("additive", True))
        amount = _num(segment.get("amount"))
        rows.append(
            {
                "key": str(segment.get("key") or ""),
                "label": str(segment.get("label") or ""),
                "unit": str(segment.get("unit") or ""),
                "amount": amount,
                "amount_text": _money(amount) if str(segment.get("unit") or "") == "CNY" else (
                    "无口径" if amount is None else f"{amount:,.4f}"
                ),
                "additive": additive,
                "additive_text": "计入毛利缺口合计" if additive else "不计入金额合计（口径不同，另行提示）",
                "basis": str(segment.get("basis") or ""),
                "note": str(segment.get("note") or ""),
            }
        )
    return rows


def _plan_card(
    card: Mapping[str, Any],
    plan_payload: Mapping[str, Any] | None,
    evidence: Mapping[str, Any] | None,
) -> dict[str, Any]:
    plan_id = str(card.get("plan_id") or "")
    payload = plan_payload if isinstance(plan_payload, Mapping) else {}
    ev = evidence if isinstance(evidence, Mapping) else {}

    def pick(key: str) -> float | None:
        value = _num(payload.get(key))
        if value is not None:
            return value
        return _num(card.get(key))

    revenue = pick("revenue_cny")
    gross_profit = pick("gross_profit_cny")
    working_capital = pick("working_capital_cny")
    working_capital_cost = pick("working_capital_cost_cny")
    otif_p10 = pick("otif_p10")
    otif_p50 = _num(payload.get("otif_p50"))
    otif_p90 = _num(payload.get("otif_p90"))
    ttr_p90 = _num(payload.get("ttr_p90_days"))

    metrics: list[dict[str, Any]] = []
    for metric in card.get("metrics") or []:
        if not isinstance(metric, Mapping):
            continue
        key = str(metric.get("metric") or "")
        status = str(metric.get("status") or "UNKNOWN")
        judge_state = str(metric.get("judge_state") or "JUDGED")
        actual = _num(metric.get("actual"))
        target = _num(metric.get("target"))
        shortfall = _num(metric.get("shortfall"))
        is_ratio = key == "otif_ratio"
        metrics.append(
            {
                "metric": key,
                "label": _METRIC_LABELS.get(key, str(metric.get("label") or key)),
                "status": status,
                "status_text": _STATUS_TEXT.get(status, status),
                "judge_state": judge_state,
                "judge_state_text": _JUDGE_STATE_TEXT.get(judge_state, judge_state),
                "target_text": "未设目标" if target is None else (_pct(target) if is_ratio else _money(target)),
                "actual_text": "无口径" if actual is None else (_pct(actual) if is_ratio else _money(actual)),
                "shortfall_text": "—" if shortfall is None else (_pct(shortfall) if is_ratio else _money(shortfall)),
                "note": str(metric.get("note") or ""),
            }
        )

    status_code = str(card.get("business_status") or "UNKNOWN")
    judged_target_count = int(_num(card.get("judged_target_count")) or 0)
    total_target_count = int(_num(card.get("total_target_count")) or 0)
    pending_target_count = max(total_target_count - judged_target_count, 0)
    judge_progress_text = (
        f"{judged_target_count}/{total_target_count} 项已判定，{pending_target_count} 项待补口径"
        if total_target_count
        else "未设任何 AOP 目标，不判定"
    )
    overlay = ev.get("des_overlay")
    overlay = overlay if isinstance(overlay, Mapping) else {}
    excluded_sites = [str(x) for x in (overlay.get("excluded_site_ids") or [])]
    otif_text = "无口径（未附带随机压测）" if otif_p10 is None else (
        f"下界 P10 {_pct(otif_p10)}"
        + (f"（P50 {_pct(otif_p50)} / P90 {_pct(otif_p90)}）" if otif_p50 is not None or otif_p90 is not None else "")
    )
    return {
        "plan_id": plan_id,
        "label": str(card.get("label") or plan_id),
        "business_status": status_code,
        "business_status_text": _STATUS_TEXT.get(status_code, status_code),
        "judged_target_count": judged_target_count,
        "total_target_count": total_target_count,
        "judge_progress_text": judge_progress_text,
        "headline": {
            "revenue_cny": revenue,
            "revenue_text": _money(revenue),
            "gross_profit_cny": gross_profit,
            "gross_profit_text": _money(gross_profit),
            "working_capital_cny": working_capital,
            "working_capital_text": _money(working_capital),
            "working_capital_cost_cny": working_capital_cost,
            "working_capital_cost_text": _money(working_capital_cost),
            "otif_p10": otif_p10,
            "otif_p50": otif_p50,
            "otif_p90": otif_p90,
            "otif_text": otif_text,
            "ttr_p90_days": ttr_p90,
            "ttr_text": _days(ttr_p90),
        },
        "metrics": metrics,
        "waterfall": _waterfall(card),
        "waterfall_total_cny": _num(card.get("waterfall_total_cny")),
        "waterfall_total_text": _waterfall_total_text(_num(card.get("waterfall_total_cny"))),
        "actions": [str(item) for item in (card.get("actions") or [])],
        "gates": {
            "kpi": _gate_block(card.get("kpi_publishable"), card.get("kpi_gate_reason")),
            "gap": _gate_block(card.get("gap_publishable"), card.get("gap_gate_reason")),
        },
        "notes": [str(item) for item in (card.get("notes") or [])],
        "evidence": {
            "des_attached": bool(ev.get("des_attached")),
            "no_job_id": ev.get("no_job_id"),
            "des_job_id": ev.get("des_job_id"),
            "iteration": ev.get("iteration"),
            "excluded_site_ids": excluded_sites,
        },
    }


def _recommendation(cards: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """确定性推荐规则：只在同时通过双门禁的方案中排序，不含任何 AI 判断。"""
    eligible = [
        card
        for card in cards
        if card["gates"]["kpi"]["state"] == "PUBLISHABLE"
        and card["gates"]["gap"]["state"] == "PUBLISHABLE"
    ]
    rule_text = (
        "排序规则（确定性）：仅在同时通过 KPI 门禁与经营缺口门禁的方案中，"
        "按毛利从高到低 → 交付下界 OTIF P10 从高到低 → 库存资金占用从低到高 → 方案编号升序取首项。"
    )
    if not eligible:
        return {
            "recommended_plan_id": None,
            "recommended_label": None,
            "basis": "没有方案同时通过双门禁，因此不给出推荐；请先补齐门禁口径后重跑。",
            "rule": rule_text,
            "eligible_plan_ids": [],
        }

    def sort_key(card: Mapping[str, Any]) -> tuple[Any, ...]:
        headline = card["headline"]
        return (
            -(headline["gross_profit_cny"] if headline["gross_profit_cny"] is not None else float("-inf")),
            -(headline["otif_p10"] if headline["otif_p10"] is not None else float("-inf")),
            headline["working_capital_cny"] if headline["working_capital_cny"] is not None else float("inf"),
            str(card["plan_id"]),
        )

    best = sorted(eligible, key=sort_key)[0]
    return {
        "recommended_plan_id": best["plan_id"],
        "recommended_label": best["label"],
        "basis": (
            f"方案 {best['label']} 同时通过双门禁，且在候选中毛利最高"
            f"（{best['headline']['gross_profit_text']}）、交付下界 {best['headline']['otif_text']}。"
        ),
        "rule": rule_text,
        "eligible_plan_ids": [card["plan_id"] for card in eligible],
        "disclaimer": "推荐仅为确定性排序结果，不构成商业决策；决策权在决策人。",
    }


def _ai_section(governance: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(governance, Mapping):
        return {
            "available": False,
            "headline": "未附分权式 AI 质询结果",
            "gate_status": None,
            "gate_label": None,
            "mandatory": [],
            "premise_challenges": [],
            "compliance_checks": [],
            "anomalies": [],
            "knowledge_insights": [],
            "non_veto_statement": "",
            "no_mutation_statement": "",
        }
    gate = governance.get("gate_summary") or {}
    mandatory = [
        {
            "challenge_id": str(item.get("challenge_id") or ""),
            "source_role": str(item.get("source_role") or ""),
            "source_label": str(item.get("source_label") or ""),
            "severity": str(item.get("severity") or ""),
            "severity_text": _SEVERITY_TEXT.get(str(item.get("severity") or ""), str(item.get("severity") or "")),
            "title": str(item.get("title") or ""),
            "summary": str(item.get("summary") or ""),
            "question": str(item.get("question") or ""),
            "suggested_action": str(item.get("suggested_action") or ""),
        }
        for item in (governance.get("mandatory_challenges") or [])
        if isinstance(item, Mapping)
    ]
    premises = [
        {
            "challenge_id": str(item.get("challenge_id") or ""),
            "title": str(item.get("title") or ""),
            "severity": str(item.get("severity") or ""),
            "severity_text": _SEVERITY_TEXT.get(str(item.get("severity") or ""), str(item.get("severity") or "")),
            "implicit_assumption": str(item.get("implicit_assumption") or ""),
            "falsification_evidence": str(item.get("falsification_evidence") or ""),
            "failure_consequence": str(item.get("failure_consequence") or ""),
            "suggested_experiment": str(item.get("suggested_experiment") or ""),
            "question_for_owner": str(item.get("question_for_owner") or ""),
        }
        for item in (governance.get("premise_challenges") or [])
        if isinstance(item, Mapping)
    ]
    checks = [
        {
            "rule_id": str(item.get("rule_id") or ""),
            "rule_name": str(item.get("rule_name") or ""),
            "status": str(item.get("status") or ""),
            "status_text": _COMPLIANCE_STATUS_TEXT.get(str(item.get("status") or ""), str(item.get("status") or "")),
            "when_triggered": str(item.get("when_triggered") or ""),
            "system_action": str(item.get("system_action") or ""),
            "field_guidance": str(item.get("field_guidance") or ""),
            "observed_value_text": str(item.get("observed_value_text") or ""),
            "threshold_text": str(item.get("threshold_text") or ""),
            "mandatory_challenge": bool(item.get("mandatory_challenge")),
        }
        for item in (governance.get("compliance_checks") or [])
        if isinstance(item, Mapping)
    ]
    anomalies = [
        {
            "anomaly_id": str(item.get("anomaly_id") or ""),
            "title": str(item.get("title") or ""),
            "severity": str(item.get("severity") or ""),
            "severity_text": _SEVERITY_TEXT.get(str(item.get("severity") or ""), str(item.get("severity") or "")),
            "impact_summary": str(item.get("impact_summary") or ""),
            "verified_facts": [str(x) for x in (item.get("verified_facts") or [])],
            "recommended_action": str(item.get("recommended_action") or ""),
        }
        for item in (governance.get("anomalies") or [])
        if isinstance(item, Mapping)
    ]
    insights = [
        {
            "insight_id": str(item.get("insight_id") or ""),
            "title": str(item.get("title") or ""),
            "domain_tag": str(item.get("domain_tag") or ""),
            "mechanism_explanation": str(item.get("mechanism_explanation") or ""),
            "candidate_levers": [str(x) for x in (item.get("candidate_levers") or [])],
            "applicable_evidence": str(item.get("applicable_evidence") or ""),
        }
        for item in (governance.get("knowledge_insights") or [])
        if isinstance(item, Mapping)
    ]
    return {
        "available": True,
        "headline": (
            f"分权式 AI 质询：{len(mandatory)} 项必答质询"
            if mandatory
            else "分权式 AI 质询：未触发必答质询"
        ),
        "gate_status": gate.get("gate_status"),
        "gate_label": gate.get("gate_label"),
        "mandatory": mandatory,
        "premise_challenges": premises,
        "compliance_checks": checks,
        "anomalies": anomalies,
        "knowledge_insights": insights,
        "non_veto_statement": str(governance.get("non_veto_statement") or ""),
        "no_mutation_statement": str(governance.get("no_mutation_statement") or ""),
    }


def _governance_technical_details(governance: Any) -> dict[str, Any]:
    """把质询报告包里的工程细节（哈希、字段名、阈值）统一收进附表，前台不展示。"""
    if not isinstance(governance, Mapping):
        return {"compliance": {}, "anomalies": {}, "premise_challenges": {}}
    return {
        "compliance": {
            str(item.get("rule_id") or ""): str(item.get("technical_detail") or "")
            for item in (governance.get("compliance_checks") or [])
            if isinstance(item, Mapping)
        },
        "anomalies": {
            str(item.get("anomaly_id") or ""): str(item.get("technical_detail") or "")
            for item in (governance.get("anomalies") or [])
            if isinstance(item, Mapping)
        },
        "premise_challenges": {
            str(item.get("challenge_id") or ""): str(item.get("technical_detail") or "")
            for item in (governance.get("premise_challenges") or [])
            if isinstance(item, Mapping)
        },
    }


@dataclass(frozen=True)
class ExecutiveBrief:
    """高管决策简报（结构化，可直接 JSON 序列化）。"""

    brief_id: str
    generated_at: str
    title: str
    draft: bool
    assumption_set_confirmed: bool
    assumption_summary: dict[str, Any]
    target: dict[str, Any]
    plan_cards: list[dict[str, Any]]
    dual_gates: dict[str, Any]
    ai_challenges: dict[str, Any]
    recommendation: dict[str, Any]
    appendix: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    brief_version: str = BRIEF_VERSION

    def as_dict(self) -> dict[str, Any]:
        return {
            "brief_id": self.brief_id,
            "brief_version": self.brief_version,
            "generated_at": self.generated_at,
            "title": self.title,
            "draft": self.draft,
            "assumption_set_confirmed": self.assumption_set_confirmed,
            "assumption_summary": self.assumption_summary,
            "target": self.target,
            "plan_cards": self.plan_cards,
            "dual_gates": self.dual_gates,
            "ai_challenges": self.ai_challenges,
            "recommendation": self.recommendation,
            "appendix": self.appendix,
            "notes": list(self.notes),
        }


def build_executive_brief(
    gap_report: Mapping[str, Any],
    *,
    plans: Sequence[Mapping[str, Any]] | None = None,
    assumption: Mapping[str, Any] | None = None,
    plan_evidence: Mapping[str, Any] | None = None,
    governance: Mapping[str, Any] | None = None,
    title: str = "高管决策简报",
    plan_sources: Sequence[Mapping[str, Any]] | None = None,
    forced_draft: bool | None = None,
) -> ExecutiveBrief:
    """由缺口报告 + 台账 + 方案证据 + 质询报告包构建简报（不重新计算任何业务数值）。"""
    if not isinstance(gap_report, Mapping):
        raise ExecutiveBriefError("BRIEF_GAP_REPORT_INVALID", "gap_report 必须是对象")
    cards = gap_report.get("cards")
    if not isinstance(cards, (list, tuple)) or not cards:
        raise ExecutiveBriefError("BRIEF_GAP_REPORT_INVALID", "gap_report.cards 必须是非空数组")

    payload_by_id: dict[str, Mapping[str, Any]] = {}
    for item in plans or []:
        if isinstance(item, Mapping) and str(item.get("plan_id") or ""):
            payload_by_id[str(item["plan_id"])] = item
    evidence_by_id = plan_evidence if isinstance(plan_evidence, Mapping) else {}

    plan_cards = [
        _plan_card(card, payload_by_id.get(str(card.get("plan_id") or "")), evidence_by_id.get(str(card.get("plan_id") or "")))
        for card in cards
        if isinstance(card, Mapping)
    ]
    if not plan_cards:
        raise ExecutiveBriefError("BRIEF_GAP_REPORT_INVALID", "gap_report.cards 中没有可用的方案权衡卡")

    kpi_blocked = [c["plan_id"] for c in plan_cards if c["gates"]["kpi"]["blocking"]]
    gap_blocked = [c["plan_id"] for c in plan_cards if c["gates"]["gap"]["blocking"]]
    dual_gates = {
        "separation_statement": (
            "两套门禁各自独立判定：KPI 门禁管「方案数值能否对外发布」，"
            "经营缺口门禁管「缺口结论口径是否齐备」；任一未通过都如实标注，不做美化。"
        ),
        "kpi": {
            "all_publishable": not kpi_blocked,
            "blocked_plan_ids": kpi_blocked,
            "headline": (
                "KPI 门禁：全部方案可发布"
                if not kpi_blocked
                else f"KPI 门禁：{len(kpi_blocked)} 套方案不可发布或未判定"
            ),
        },
        "gap": {
            "all_publishable": not gap_blocked,
            "blocked_plan_ids": gap_blocked,
            "headline": (
                "经营缺口门禁：全部方案可发布"
                if not gap_blocked
                else f"经营缺口门禁：{len(gap_blocked)} 套方案不可发布"
            ),
        },
    }

    assumption_summary = _assumption_summary(assumption)
    confirmed = bool(gap_report.get("assumption_set_confirmed")) and assumption_summary["confirmed"]
    if forced_draft is None:
        draft = not confirmed
    else:
        draft = bool(forced_draft)
        if draft:
            # 无状态沙盘：强制草稿态，绝不继承输入里的「已确认」标记
            confirmed = False
            assumption_summary["confirmed"] = False
            assumption_summary["confirmed_text"] = "未确认（草稿态）"
            assumption_summary["headline"] = (
                f"商业假设台账「{assumption_summary.get('name') or '未命名'}」（沙盘草稿态·未确认）"
                if assumption_summary["registered"]
                else "未登记商业假设台账（沙盘草稿态）"
            )

    target_raw = gap_report.get("target") if isinstance(gap_report.get("target"), Mapping) else {}
    target = {
        "revenue_cny": _num(target_raw.get("revenue_cny")),
        "revenue_text": _money(_num(target_raw.get("revenue_cny"))),
        "gross_profit_cny": _num(target_raw.get("gross_profit_cny")),
        "gross_profit_text": _money(_num(target_raw.get("gross_profit_cny"))),
        "working_capital_cny": _num(target_raw.get("working_capital_cny")),
        "working_capital_text": _money(_num(target_raw.get("working_capital_cny"))),
        "otif_ratio": _num(target_raw.get("otif_ratio")),
        "otif_text": _pct(_num(target_raw.get("otif_ratio"))),
    }

    ai_section = _ai_section(governance)
    notes = [str(item) for item in (gap_report.get("notes") or [])]
    if draft:
        notes.append("本简报为草稿态：商业假设台账未确认，不得作为正式经营承诺依据。")

    appendix = {
        "plan_sources": [dict(item) for item in (plan_sources or []) if isinstance(item, Mapping)],
        "assumption_raw": dict(assumption) if isinstance(assumption, Mapping) else None,
        "gate_reasons": {
            "kpi": {c["plan_id"]: c["gates"]["kpi"]["reason"] for c in plan_cards},
            "gap": {c["plan_id"]: c["gates"]["gap"]["reason"] for c in plan_cards},
        },
        "governance": {
            "review_id": (governance or {}).get("review_id") if isinstance(governance, Mapping) else None,
            "evidence_sha256": (governance or {}).get("evidence_sha256") if isinstance(governance, Mapping) else None,
            "engine_version": (governance or {}).get("governance_engine_version")
            if isinstance(governance, Mapping)
            else None,
            "isolation_audits": (governance or {}).get("isolation_audits")
            if isinstance(governance, Mapping)
            else None,
            "thresholds": (governance or {}).get("thresholds") if isinstance(governance, Mapping) else None,
            "technical_details": _governance_technical_details(governance),
        },
        "baseline_plan_id": gap_report.get("baseline_plan_id"),
        "caliber_notes": [str(item) for item in (gap_report.get("notes") or [])],
    }

    return ExecutiveBrief(
        brief_id=f"BRIEF_{uuid4().hex[:10].upper()}",
        generated_at=datetime.now(timezone.utc).isoformat(),
        title=str(title or "高管决策简报"),
        draft=draft,
        assumption_set_confirmed=confirmed,
        assumption_summary=assumption_summary,
        target=target,
        plan_cards=plan_cards,
        dual_gates=dual_gates,
        ai_challenges=ai_section,
        recommendation=_recommendation(plan_cards),
        appendix=appendix,
        notes=notes,
    )


# ---------------------------------------------------------------------------
# HTML 简报
# ---------------------------------------------------------------------------

_HTML_STYLE = """
body{font-family:"Microsoft YaHei","PingFang SC",sans-serif;margin:24px;color:#1f2933;line-height:1.6}
h1{font-size:22px;margin-bottom:4px}
h2{font-size:17px;margin-top:28px;border-left:4px solid #2f6feb;padding-left:8px}
h3{font-size:15px;margin-top:18px}
table{border-collapse:collapse;width:100%;margin:8px 0;font-size:13px}
th,td{border:1px solid #d7dde5;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#f2f5f9}
.badge{display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;font-weight:600}
.ok{background:#e6f6ec;color:#1a7f4b}
.block{background:#fdecea;color:#b3261e}
.warn{background:#fff4e5;color:#a15c00}
.draft-banner{background:#fff4e5;border:1px solid #f0c27a;padding:10px 14px;border-radius:6px;margin:12px 0}
.card{border:1px solid #d7dde5;border-radius:6px;padding:12px 14px;margin:12px 0}
.kv{font-size:13px;color:#52606d}
details{margin-top:10px;background:#f8fafc;border:1px solid #e3e8ef;border-radius:6px;padding:8px 12px}
summary{cursor:pointer;font-weight:600}
ul{margin:6px 0 6px 20px}
"""


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _gate_badge(gate: Mapping[str, Any]) -> str:
    css = "ok" if gate["state"] == "PUBLISHABLE" else ("block" if gate["state"] == "BLOCKED" else "warn")
    return f'<span class="badge {css}">{_esc(gate["text"])}</span>'


def render_executive_brief_html(brief: ExecutiveBrief | Mapping[str, Any]) -> str:
    """渲染自包含 HTML 简报（前台通俗中文，工程细节折叠进附表）。"""
    data = brief.as_dict() if isinstance(brief, ExecutiveBrief) else dict(brief)
    parts: list[str] = [
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">",
        f"<title>{_esc(data['title'])}</title><style>{_HTML_STYLE}</style></head><body>",
        f"<h1>{_esc(data['title'])}</h1>",
        f"<div class=\"kv\">简报编号 {_esc(data['brief_id'])} · 生成时间 {_esc(data['generated_at'])}</div>",
    ]
    if data["draft"]:
        parts.append(
            "<div class=\"draft-banner\"><strong>草稿态</strong>：商业假设台账未确认，"
            "本简报不得作为正式经营承诺依据。</div>"
        )

    # 一、结论摘要
    rec = data["recommendation"]
    ai = data["ai_challenges"]
    parts.append("<h2>一、结论摘要</h2><ul>")
    parts.append(f"<li>推荐方案：{_esc(rec.get('recommended_label') or '不给出推荐')}；{_esc(rec.get('basis'))}</li>")
    parts.append(f"<li>{_esc(data['dual_gates']['kpi']['headline'])}</li>")
    parts.append(f"<li>{_esc(data['dual_gates']['gap']['headline'])}</li>")
    parts.append(f"<li>{_esc(ai.get('headline') or '未附分权式 AI 质询结果')}</li>")
    parts.append("</ul>")
    parts.append(f"<div class=\"kv\">{_esc(rec.get('rule'))}</div>")
    if rec.get("disclaimer"):
        parts.append(f"<div class=\"kv\">{_esc(rec['disclaimer'])}</div>")

    # 二、商业假设台账
    summary = data["assumption_summary"]
    parts.append("<h2>二、商业假设台账</h2>")
    parts.append(
        f"<p>{_esc(summary['headline'])} · 确认态：{_esc(summary['confirmed_text'])} · "
        f"已登记假设 {int(summary['applied_count'])} 条 · 合并冲突 {int(summary['merge_conflict_count'])} 处</p>"
    )
    if summary["items"]:
        parts.append(
            "<table><tr><th>假设类型</th><th>作用域</th><th>对象</th><th>取值</th><th>说明</th></tr>"
        )
        for item in summary["items"]:
            parts.append(
                "<tr>"
                f"<td>{_esc(item['type_text'])}</td><td>{_esc(item['scope'])}</td>"
                f"<td>{_esc(item['target_id'] or '全局')}</td><td>{_esc(item['value_text'])}</td>"
                f"<td>{_esc(item['note'])}</td></tr>"
            )
        parts.append("</table>")
    parts.append(
        "<details><summary>工程细节：假设集编号与版本哈希</summary>"
        f"<div class=\"kv\">assumption_set_id={_esc(summary.get('assumption_set_id'))}；"
        f"version_hash={_esc(summary.get('version_hash'))}</div></details>"
    )

    # 三、AOP 缺口瀑布
    target = data["target"]
    parts.append("<h2>三、AOP 目标与缺口瀑布</h2>")
    parts.append(
        f"<p class=\"kv\">目标：收入 {_esc(target['revenue_text'])} · 毛利 {_esc(target['gross_profit_text'])} · "
        f"库存资金占用上限 {_esc(target['working_capital_text'])} · 准时交付率 {_esc(target['otif_text'])}</p>"
    )
    for card in data["plan_cards"]:
        parts.append(f"<h3>方案 {_esc(card['label'])}（{_esc(card['business_status_text'])}）</h3>")
        if card["waterfall"]:
            parts.append(
                "<table><tr><th>缺口构成</th><th>金额/数值</th><th>是否计入毛利缺口合计</th><th>口径说明</th></tr>"
            )
            for row in card["waterfall"]:
                parts.append(
                    "<tr>"
                    f"<td>{_esc(row['label'])}</td><td>{_esc(row['amount_text'])}</td>"
                    f"<td>{_esc(row['additive_text'])}</td>"
                    f"<td>{_esc(row['basis'] or row['note'])}</td></tr>"
                )
            parts.append("</table>")
            parts.append(
                f"<div class=\"kv\">可加段合计（毛利缺口）：{_esc(card['waterfall_total_text'])}；"
                "营运资金占用与 OTIF 下界为非可加项，单独提示、不并入金额合计。</div>"
            )
        else:
            parts.append(
                f"<p class=\"kv\">该方案无缺口瀑布段；可加段合计（毛利缺口）："
                f"{_esc(card['waterfall_total_text'])}。</p>"
            )

    # 四、备选方案权衡卡
    parts.append("<h2>四、备选方案权衡卡</h2>")
    for card in data["plan_cards"]:
        head = card["headline"]
        parts.append(f"<div class=\"card\"><h3>{_esc(card['label'])}</h3>")
        parts.append(
            "<table><tr><th>毛利</th><th>库存资金占用</th><th>营运资金成本</th>"
            "<th>准时交付率（OTIF）</th><th>恢复时间（TTR P90）</th></tr><tr>"
            f"<td>{_esc(head['gross_profit_text'])}</td>"
            f"<td>{_esc(head['working_capital_text'])}</td>"
            f"<td>{_esc(head['working_capital_cost_text'])}</td>"
            f"<td>{_esc(head['otif_text'])}</td>"
            f"<td>{_esc(head['ttr_text'])}</td></tr></table>"
        )
        parts.append("<div class=\"kv\">库存资金占用（存量）与营运资金成本（占用额×资金成本）分列呈现，不合并。</div>")
        parts.append(
            f"<div class=\"kv\">经营状态：{_esc(card['business_status_text'])} · "
            f"口径判定进度：{_esc(card['judge_progress_text'])}</div>"
        )
        if card["metrics"]:
            parts.append("<table><tr><th>指标</th><th>目标</th><th>实际</th><th>缺口</th><th>判定</th><th>判定态</th></tr>")
            for metric in card["metrics"]:
                parts.append(
                    "<tr>"
                    f"<td>{_esc(metric['label'])}</td><td>{_esc(metric['target_text'])}</td>"
                    f"<td>{_esc(metric['actual_text'])}</td><td>{_esc(metric['shortfall_text'])}</td>"
                    f"<td>{_esc(metric['status_text'])}</td>"
                    f"<td>{_esc(metric['judge_state_text'])}</td></tr>"
                )
            parts.append("</table>")
        parts.append("<p><strong>行动建议（确定性规则）：</strong></p><ul>")
        for action in card["actions"]:
            parts.append(f"<li>{_esc(action)}</li>")
        parts.append("</ul>")
        parts.append(
            f"<p>KPI 门禁 {_gate_badge(card['gates']['kpi'])} · "
            f"经营缺口门禁 {_gate_badge(card['gates']['gap'])}</p>"
        )
        parts.append("</div>")

    # 五、双门禁
    parts.append("<h2>五、双门禁状态</h2>")
    parts.append(f"<p class=\"kv\">{_esc(data['dual_gates']['separation_statement'])}</p>")
    parts.append("<table><tr><th>方案</th><th>KPI 门禁</th><th>KPI 门禁原因</th><th>经营缺口门禁</th><th>缺口门禁原因</th></tr>")
    for card in data["plan_cards"]:
        parts.append(
            "<tr>"
            f"<td>{_esc(card['label'])}</td>"
            f"<td>{_gate_badge(card['gates']['kpi'])}</td><td>{_esc(card['gates']['kpi']['reason'])}</td>"
            f"<td>{_gate_badge(card['gates']['gap'])}</td><td>{_esc(card['gates']['gap']['reason'])}</td>"
            "</tr>"
        )
    parts.append("</table>")

    # 六、AI 质询
    parts.append("<h2>六、分权式 AI 质询与前提挑战</h2>")
    if not ai.get("available"):
        parts.append("<p class=\"kv\">未附分权式 AI 质询结果。</p>")
    else:
        parts.append(f"<p>{_esc(ai['headline'])}（门控状态：{_esc(ai.get('gate_label') or ai.get('gate_status'))}）</p>")
        if ai["mandatory"]:
            parts.append("<h3>必答质询</h3><table><tr><th>来源</th><th>严重度</th><th>质询</th><th>建议动作</th></tr>")
            for item in ai["mandatory"]:
                parts.append(
                    "<tr>"
                    f"<td>{_esc(item['source_label'])}</td><td>{_esc(item['severity_text'])}</td>"
                    f"<td>{_esc(item['title'])}：{_esc(item['question'])}</td>"
                    f"<td>{_esc(item['suggested_action'])}</td></tr>"
                )
            parts.append("</table>")
        if ai["premise_challenges"]:
            parts.append("<h3>前提挑战</h3>")
            for item in ai["premise_challenges"]:
                parts.append(
                    f"<div class=\"card\"><strong>{_esc(item['title'])}</strong>"
                    f"（{_esc(item['severity_text'])}）<ul>"
                    f"<li>隐含前提：{_esc(item['implicit_assumption'])}</li>"
                    f"<li>反证依据：{_esc(item['falsification_evidence'])}</li>"
                    f"<li>失效后果：{_esc(item['failure_consequence'])}</li>"
                    f"<li>建议实验：{_esc(item['suggested_experiment'])}</li>"
                    f"<li>待决策人回答：{_esc(item['question_for_owner'])}</li></ul></div>"
                )
        if ai["compliance_checks"]:
            parts.append("<h3>规则合规核查</h3><table><tr><th>规则</th><th>结论</th><th>观测值</th><th>红线</th><th>处理动作</th></tr>")
            for item in ai["compliance_checks"]:
                parts.append(
                    "<tr>"
                    f"<td>{_esc(item['rule_name'])}</td><td>{_esc(item['status_text'])}</td>"
                    f"<td>{_esc(item['observed_value_text'])}</td><td>{_esc(item['threshold_text'])}</td>"
                    f"<td>{_esc(item['system_action'])}</td></tr>"
                )
            parts.append("</table>")
        if ai["anomalies"]:
            parts.append("<h3>异常诊断</h3><ul>")
            for item in ai["anomalies"]:
                parts.append(
                    f"<li>{_esc(item['title'])}（{_esc(item['severity_text'])}）：{_esc(item['impact_summary'])}；"
                    f"建议：{_esc(item['recommended_action'])}</li>"
                )
            parts.append("</ul>")
        if ai["knowledge_insights"]:
            parts.append("<h3>知识拓展</h3><ul>")
            for item in ai["knowledge_insights"]:
                parts.append(f"<li>{_esc(item['title'])}：{_esc(item['mechanism_explanation'])}</li>")
            parts.append("</ul>")
        parts.append(f"<p class=\"kv\">{_esc(ai['non_veto_statement'])}</p>")
        parts.append(f"<p class=\"kv\">{_esc(ai['no_mutation_statement'])}</p>")

    # 附表
    parts.append("<h2>附表：工程细节</h2><details><summary>展开工程细节（job 编号、哈希、原始口径说明）</summary>")
    parts.append("<table><tr><th>方案</th><th>NO 任务</th><th>DES 任务</th><th>解池序号</th><th>关闭站点</th></tr>")
    for card in data["plan_cards"]:
        ev = card["evidence"]
        parts.append(
            "<tr>"
            f"<td>{_esc(card['plan_id'])}</td><td>{_esc(ev.get('no_job_id'))}</td>"
            f"<td>{_esc(ev.get('des_job_id') or '未附带')}</td><td>{_esc(ev.get('iteration'))}</td>"
            f"<td>{_esc('、'.join(ev.get('excluded_site_ids') or []) or '无')}</td></tr>"
        )
    parts.append("</table>")
    parts.append(
        "<pre class=\"kv\">"
        + _esc(json.dumps(data["appendix"], ensure_ascii=False, indent=2, default=str))
        + "</pre></details>"
    )
    if data["notes"]:
        parts.append("<h3>口径说明</h3><ul>")
        for note in data["notes"]:
            parts.append(f"<li>{_esc(note)}</li>")
        parts.append("</ul>")
    parts.append("</body></html>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# Excel 核对包
# ---------------------------------------------------------------------------


def write_executive_brief_xlsx(brief: ExecutiveBrief | Mapping[str, Any], out_path: str | Path) -> Path:
    """导出 Excel 核对包（多 sheet，供财务与计划逐项核对）。"""
    data = brief.as_dict() if isinstance(brief, ExecutiveBrief) else dict(brief)
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "简报摘要"
    ws.append(["项目", "内容"])
    ws.append(["简报编号", data["brief_id"]])
    ws.append(["生成时间", data["generated_at"]])
    ws.append(["草稿态", "是（假设集未确认）" if data["draft"] else "否"])
    ws.append(["假设台账", data["assumption_summary"]["headline"]])
    ws.append(["假设确认态", data["assumption_summary"]["confirmed_text"]])
    ws.append(["假设版本哈希", data["assumption_summary"].get("version_hash") or ""])
    ws.append(["推荐方案", data["recommendation"].get("recommended_label") or "不给出推荐"])
    ws.append(["推荐依据", data["recommendation"].get("basis") or ""])
    ws.append(["排序规则", data["recommendation"].get("rule") or ""])
    ws.append(["KPI 门禁", data["dual_gates"]["kpi"]["headline"]])
    ws.append(["经营缺口门禁", data["dual_gates"]["gap"]["headline"]])
    ws.append(["门禁分离说明", data["dual_gates"]["separation_statement"]])
    ws.append(["AI 质询", data["ai_challenges"].get("headline") or ""])
    for note in data["notes"]:
        ws.append(["口径说明", note])

    ws_cards = wb.create_sheet("方案权衡卡")
    ws_cards.append(
        [
            "方案编号",
            "方案名称",
            "业务状态",
            "收入",
            "毛利",
            "库存资金占用",
            "营运资金成本",
            "OTIF P10",
            "OTIF P50",
            "OTIF P90",
            "TTR P90（天）",
            "KPI 门禁",
            "经营缺口门禁",
            "行动建议",
            "口径判定进度",
        ]
    )
    for card in data["plan_cards"]:
        head = card["headline"]
        ws_cards.append(
            [
                card["plan_id"],
                card["label"],
                card["business_status_text"],
                head["revenue_cny"],
                head["gross_profit_cny"],
                head["working_capital_cny"],
                head["working_capital_cost_cny"],
                head["otif_p10"],
                head["otif_p50"],
                head["otif_p90"],
                head["ttr_p90_days"],
                card["gates"]["kpi"]["text"],
                card["gates"]["gap"]["text"],
                "；".join(card["actions"]),
                card["judge_progress_text"],
            ]
        )

    ws_wf = wb.create_sheet("缺口瀑布")
    ws_wf.append(["方案编号", "缺口构成", "金额/数值", "单位", "是否计入合计", "口径说明"])
    for card in data["plan_cards"]:
        for row in card["waterfall"]:
            ws_wf.append(
                [
                    card["plan_id"],
                    row["label"],
                    row["amount"],
                    row["unit"],
                    "是" if row["additive"] else "否（非可加）",
                    row["basis"] or row["note"],
                ]
            )
        ws_wf.append(
            [
                card["plan_id"],
                "可加段合计（毛利缺口）",
                card["waterfall_total_cny"]
                if card["waterfall_total_cny"] is not None
                else "缺少毛利口径，无法计算",
                "CNY",
                "合计",
                "",
            ]
        )

    ws_gates = wb.create_sheet("双门禁")
    ws_gates.append(["方案编号", "KPI 门禁状态", "KPI 门禁原因", "经营缺口门禁状态", "经营缺口门禁原因"])
    for card in data["plan_cards"]:
        ws_gates.append(
            [
                card["plan_id"],
                card["gates"]["kpi"]["text"],
                card["gates"]["kpi"]["reason"],
                card["gates"]["gap"]["text"],
                card["gates"]["gap"]["reason"],
            ]
        )

    ws_ai = wb.create_sheet("AI质询")
    ws_ai.append(["类别", "编号", "标题", "严重度/结论", "质询问题", "建议动作"])
    for item in data["ai_challenges"].get("mandatory") or []:
        ws_ai.append(
            ["必答质询", item["challenge_id"], item["title"], item["severity_text"], item["question"], item["suggested_action"]]
        )
    for item in data["ai_challenges"].get("premise_challenges") or []:
        ws_ai.append(
            [
                "前提挑战",
                item["challenge_id"],
                item["title"],
                item["severity_text"],
                item["question_for_owner"],
                item["suggested_experiment"],
            ]
        )
    for item in data["ai_challenges"].get("compliance_checks") or []:
        ws_ai.append(
            ["规则合规", item["rule_id"], item["rule_name"], item["status_text"], item["observed_value_text"], item["field_guidance"]]
        )
    for item in data["ai_challenges"].get("anomalies") or []:
        ws_ai.append(
            ["异常诊断", item["anomaly_id"], item["title"], item["severity_text"], item["impact_summary"], item["recommended_action"]]
        )

    ws_as = wb.create_sheet("假设台账")
    ws_as.append(["假设类型", "作用域", "对象", "字段", "取值", "来源表", "备注"])
    for item in data["assumption_summary"]["items"]:
        ws_as.append(
            [
                item["type_text"],
                item["scope"],
                item["target_id"],
                item["field"],
                item["value_text"],
                item["source_table"],
                item["note"],
            ]
        )

    ws_app = wb.create_sheet("工程附表")
    ws_app.append(["键", "值"])
    for card in data["plan_cards"]:
        ev = card["evidence"]
        ws_app.append([f"{card['plan_id']}.no_job_id", ev.get("no_job_id")])
        ws_app.append([f"{card['plan_id']}.des_job_id", ev.get("des_job_id") or "未附带"])
        ws_app.append([f"{card['plan_id']}.iteration", ev.get("iteration")])
        ws_app.append([f"{card['plan_id']}.excluded_site_ids", "、".join(ev.get("excluded_site_ids") or [])])
    ws_app.append(["appendix", json.dumps(data["appendix"], ensure_ascii=False, default=str)])

    wb.save(path)
    return path


__all__ = [
    "BRIEF_VERSION",
    "ExecutiveBrief",
    "ExecutiveBriefError",
    "build_executive_brief",
    "render_executive_brief_html",
    "write_executive_brief_xlsx",
]
