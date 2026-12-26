"""Phase 4 / 4.3：高管决策分权式 AI 质询管线（确定性规则、零 LLM 数值估算）。

本模块**复用** :mod:`engine.ai_governance.contracts` 的四角色契约与隔离审计口径，**不触碰**
既有 :mod:`engine.ai_governance.agents` / :mod:`engine.ai_governance.orchestrator` /
:mod:`engine.ai_governance.isolation`（``/api/governance/*`` 零破坏），只在其之上新增一条
面向「商业假设台账 + AOP 缺口报告 + NO/DES 压测结果 + 双门禁」的高管质询管线：

* 四角色严格隔离：知识拓展 / 异常诊断 / 规则合规 / 对抗式前提证伪，各角色只消费自己的
  白名单只读切片（``MappingProxyType``）并留存 canonical JSON sha256 审计；
* 治理红线：AI 仅行使**强制质询权**，不授予商业决策硬否决权；**不修改**任何输入表、假设
  台账或求解数值（入口深拷贝 + 只读切片）；**禁止**由大模型估算业务数字——所有数值均直接
  引用确定性计算结果，并通过 :class:`AnomalyEvidenceReference` 指回证据字段；
* 强制质询项至少覆盖：假设集未确认草稿态、``kpi_publishable`` / ``gap_publishable``
  不可发布、未做 DES 压测仅以 NO 服务率代理、高单点关站/断供导致的 OTIF P10 下界风险、
  极端乘子与 ``merge_conflicts`` 前提挑战。

输入证据（纯字典，零 DB、零求解）：

``{"gap_report": FinancialGapReport.as_dict(), "plans": [plan_financials_payload, ...],
   "assumption": {"assumption_set_id", "name", "version_hash", "confirmed",
                  "applied_assumptions": [...], "merge_conflicts": [...]},
   "plan_evidence": {plan_id: {"des_attached", "no_service_level", "otif_band", "ttr_band",
                               "des_overlay": {...}}}}``
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from engine.ai_governance.contracts import (
    AgentRoleId,
    AnomalyEvidenceReference,
    AnomalyFinding,
    ComplianceCheckItem,
    GovernanceGateSummary,
    KnowledgeInsight,
    MandatoryChallengeItem,
    PremiseChallenge,
    RoleIsolationAudit,
)

EXECUTIVE_ENGINE_VERSION = "executive-deterministic-rules-v1"

ERR_EVIDENCE_INVALID = "EXECUTIVE_EVIDENCE_INVALID"
ERR_GAP_REPORT_INVALID = "EXECUTIVE_GAP_REPORT_INVALID"
ERR_THRESHOLDS_INVALID = "EXECUTIVE_THRESHOLDS_INVALID"

#: 缺口指标 → 通俗中文标签（与 4.1-1 口径一致，前台不暴露变量名）
_METRIC_LABELS: dict[str, str] = {
    "revenue_cny": "收入",
    "gross_profit_cny": "毛利",
    "working_capital_cny": "库存资金占用",
    "otif_ratio": "准时交付率（OTIF）",
}

#: 缺口指标 → ``PlanFinancials`` / 权衡卡字段
_METRIC_ATTRS: dict[str, str] = {
    "revenue_cny": "revenue_cny",
    "gross_profit_cny": "gross_profit_cny",
    "working_capital_cny": "working_capital_cny",
    "otif_ratio": "otif_p10",
}

#: 可判定为「乘子」的假设字段（按字段名含 multiplier 识别，覆盖单值与按对象/按期字典）
_MULTIPLIER_FIELD_MARKER = "multiplier"

NO_MUTATION_STATEMENT = (
    "本管线仅读取输入证据并生成质询清单：不修改任何输入表、假设台账或求解数值，"
    "不覆盖任何已计算结果；所有引用数值均直接来自确定性计算结果并附证据字段来源，"
    "不含任何大模型估算。"
)

NON_VETO_STATEMENT = (
    "分权式 AI 质询仅拥有强制质询权，不对商业决策行使硬否决权；"
    "决策人在逐项回应质询并签署风险承担声明后，即可按商业判断放行或退回修订。"
)


class ExecutiveGovernanceError(ValueError):
    """高管质询管线的显式 fail-closed 错误（带稳定错误码与结构化明细）。"""

    def __init__(self, error_code: str, message: str, *, detail: Mapping[str, Any] | None = None) -> None:
        super().__init__(f"ERROR[{error_code}]：{message}")
        self.error_code = error_code
        self.message = message
        self.detail = dict(detail or {})

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.error_code, "message": self.message, "detail": self.detail}


class ExecutiveThresholds(BaseModel):
    """高管质询可配置阈值（全部为治理红线，不参与任何业务数值计算）。"""

    min_otif_p10: float = Field(default=0.90, ge=0.50, le=1.0)
    max_ttr_p90_days: float = Field(default=30.0, ge=1.0, le=365.0)
    max_excluded_site_ratio: float = Field(default=0.30, ge=0.0, le=1.0)
    extreme_multiplier_deviation: float = Field(default=0.20, ge=0.0, le=0.9)
    max_merge_conflicts: int = Field(default=0, ge=0)


class ExecutiveReviewPacket(BaseModel):
    """高管决策分权质询报告包（只读规则解释，不含任何决策结论）。"""

    review_id: str
    created_at: str
    governance_engine_version: str = EXECUTIVE_ENGINE_VERSION
    explanation_mode: Literal["READ_ONLY_RULE_EXPLANATION"] = "READ_ONLY_RULE_EXPLANATION"
    draft: bool
    assumption_set_confirmed: bool
    thresholds: ExecutiveThresholds
    evidence_sha256: str
    gate_summary: GovernanceGateSummary
    isolation_audits: list[RoleIsolationAudit]
    anomalies: list[AnomalyFinding]
    compliance_checks: list[ComplianceCheckItem]
    premise_challenges: list[PremiseChallenge]
    knowledge_insights: list[KnowledgeInsight]
    mandatory_challenges: list[MandatoryChallengeItem]
    non_veto_statement: str = NON_VETO_STATEMENT
    no_mutation_statement: str = NO_MUTATION_STATEMENT
    notes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 角色白名单（镜像 isolation.py 口径：只允许本角色需要的字段）
# ---------------------------------------------------------------------------

_ROLE_SPECS: dict[AgentRoleId, dict[str, Any]] = {
    "knowledge_expander": {
        "role_title": "模块一 · 知识拓展（网络结构与治理模式）",
        "objective": "仅基于方案结构轮廓（关站集中度、压测覆盖、假设登记量）给出跨层管理洞察，不接触门禁结论与审批偏好。",
        "allowed_fields": [
            "plan_count",
            "plans_with_des_count",
            "excluded_site_ids",
            "excluded_site_count",
            "sites_total_max",
            "excluded_site_ratio_max",
            "assumption_present",
            "applied_assumption_count",
        ],
        "blocked_fields": [
            "plan_metrics",
            "kpi_unpublishable_plan_ids",
            "gap_unpublishable_plan_ids",
            "compliance_checks",
            "premise_challenges",
        ],
    },
    "anomaly_diagnoser": {
        "role_title": "模块二 · 异常诊断（确定性数值与证据链）",
        "objective": "仅基于确定性计算数值（OTIF 下界、恢复时间、缺口状态）定位异常现象，严分已核验事实与待查假设。",
        "allowed_fields": [
            "plan_metrics",
            "otif_p10_min",
            "otif_p10_max",
            "ttr_p90_days_max",
            "missing_otif_plan_ids",
            "gap_exceeded_metrics",
            "min_otif_p10_threshold",
            "max_ttr_p90_days_threshold",
        ],
        "blocked_fields": [
            "knowledge_insights",
            "assumption_confirmed",
            "merge_conflicts",
            "extreme_multipliers",
        ],
    },
    "compliance_auditor": {
        "role_title": "模块三 · 规则合规（双门禁与发布红线）",
        "objective": "对照假设确认态、KPI 发布门禁、经营缺口发布门禁与随机压测证据红线逐项核查并触发强制质询。",
        "allowed_fields": [
            "assumption_present",
            "assumption_confirmed",
            "assumption_version_hash",
            "kpi_unpublishable_plan_ids",
            "kpi_gate_reasons",
            "gap_unpublishable_plan_ids",
            "gap_gate_reasons",
            "plans_without_des_ids",
            "plans_without_des_count",
            "otif_p10_min",
            "min_otif_p10_threshold",
            "ttr_p90_days_max",
            "max_ttr_p90_days_threshold",
        ],
        "blocked_fields": [
            "knowledge_insights",
            "plan_metrics",
            "extreme_multipliers",
            "merge_conflicts",
        ],
    },
    "premise_falsifier": {
        "role_title": "模块四 · 对抗式前提证伪（红军脆弱性攻击）",
        "objective": "独立搜寻结论成立所依赖的隐含乐观前提（草稿态、代理口径、单点关站、极端乘子、合并冲突）并提出必答质询。",
        "allowed_fields": [
            "assumption_present",
            "assumption_confirmed",
            "extreme_multipliers",
            "extreme_multiplier_threshold",
            "merge_conflict_count",
            "merge_conflicts",
            "plans_without_des_ids",
            "des_attached_by_plan",
            "no_service_level_by_plan",
            "excluded_site_ids",
            "excluded_site_count",
            "excluded_sites_by_plan",
            "excluded_site_ratio_by_plan",
            "excluded_site_ratio_max",
            "max_excluded_site_ratio_threshold",
            "otif_p10_min",
            "min_otif_p10_threshold",
        ],
        "blocked_fields": [
            "knowledge_insights",
            "plan_metrics",
            "kpi_gate_reasons",
            "gap_gate_reasons",
        ],
    },
}


# ---------------------------------------------------------------------------
# 证据归一与事实提取（确定性、零估算）
# ---------------------------------------------------------------------------


def _num(value: Any) -> float | None:
    """把确定性计算结果转成 float；``None`` / 空串 / 非数值一律返回 ``None``（不猜测）。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item) for item in value]


def _normalize_assumption(block: Any) -> dict[str, Any] | None:
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise ExecutiveGovernanceError(
            ERR_EVIDENCE_INVALID, "assumption 必须是对象（商业假设台账摘要）"
        )
    applied: list[dict[str, Any]] = []
    for item in block.get("applied_assumptions") or []:
        if not isinstance(item, Mapping):
            continue
        applied.append(
            {
                "assumption_type": str(item.get("assumption_type") or ""),
                "scope": str(item.get("scope") or ""),
                "target_id": str(item.get("target_id") or ""),
                "field": str(item.get("field") or ""),
                "value": item.get("value"),
                "effect": str(item.get("effect") or ""),
                "source_table": str(item.get("source_table") or ""),
                "note": str(item.get("note") or ""),
            }
        )
    conflicts: list[dict[str, Any]] = []
    for item in block.get("merge_conflicts") or []:
        conflicts.append(dict(item) if isinstance(item, Mapping) else {"detail": str(item)})
    version_hash = str(block.get("version_hash") or "").strip()
    set_id = str(block.get("assumption_set_id") or "").strip()
    return {
        "assumption_set_id": set_id or None,
        "name": str(block.get("name") or ""),
        "version_hash": version_hash or None,
        "confirmed": bool(block.get("confirmed")),
        "applied_assumptions": applied,
        "merge_conflicts": conflicts,
    }


def _plan_metrics_from_card(card: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "plan_id": str(card.get("plan_id") or ""),
        "label": str(card.get("label") or ""),
        "business_status": str(card.get("business_status") or "UNKNOWN"),
        "revenue_cny": None,
        "gross_profit_cny": None,
        "working_capital_cny": _num(card.get("working_capital_cny")),
        "working_capital_cost_cny": _num(card.get("working_capital_cost_cny")),
        "otif_p10": _num(card.get("otif_p10")),
        "otif_p50": None,
        "otif_p90": None,
        "ttr_p90_days": None,
        "kpi_publishable": card.get("kpi_publishable"),
        "kpi_gate_reason": str(card.get("kpi_gate_reason") or ""),
        "gap_publishable": card.get("gap_publishable"),
        "gap_gate_reason": str(card.get("gap_gate_reason") or ""),
        "caliber_gaps": {},
    }
    for metric in card.get("metrics") or []:
        if not isinstance(metric, Mapping):
            continue
        attr = _METRIC_ATTRS.get(str(metric.get("metric") or ""))
        if attr and out.get(attr) is None:
            out[attr] = _num(metric.get("actual"))
    return out


def _gap_exceeded_metrics(cards: Sequence[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for card in cards:
        if not isinstance(card, Mapping):
            continue
        plan_id = str(card.get("plan_id") or "")
        for metric in card.get("metrics") or []:
            if not isinstance(metric, Mapping):
                continue
            status = str(metric.get("status") or "")
            if status not in ("AT_RISK", "GAP_EXCEEDED"):
                continue
            key = str(metric.get("metric") or "")
            out.append(
                {
                    "plan_id": plan_id,
                    "metric": key,
                    "label": _METRIC_LABELS.get(key, key),
                    "status": status,
                    "actual": _num(metric.get("actual")),
                    "target": _num(metric.get("target")),
                    "shortfall": _num(metric.get("shortfall")),
                    "shortfall_ratio": _num(metric.get("shortfall_ratio")),
                }
            )
    return out


def _extreme_multipliers(
    applied: Sequence[Mapping[str, Any]], threshold: float
) -> list[dict[str, Any]]:
    """识别偏离基准（1.0）达到阈值或取值非正的乘子假设（确定性比较，不做任何估算）。"""
    out: list[dict[str, Any]] = []
    for item in applied:
        field = str(item.get("field") or "")
        if _MULTIPLIER_FIELD_MARKER not in field.lower():
            continue
        value = item.get("value")
        pairs: list[tuple[str, float | None]] = []
        if isinstance(value, Mapping):
            pairs = [(str(key), _num(val)) for key, val in sorted(value.items())]
        else:
            label = str(item.get("target_id") or item.get("scope") or "全局")
            pairs = [(label, _num(value))]
        for label, numeric in pairs:
            if numeric is None:
                continue
            deviation = round(abs(numeric - 1.0), 6)
            if numeric <= 0.0 or deviation >= threshold:
                out.append(
                    {
                        "assumption_type": str(item.get("assumption_type") or ""),
                        "scope": str(item.get("scope") or ""),
                        "target_id": str(item.get("target_id") or ""),
                        "field": field,
                        "label": label,
                        "value": numeric,
                        "deviation": deviation,
                    }
                )
    return out


def _plan_evidence_facts(
    plan_evidence: Any, plan_ids: Sequence[str]
) -> dict[str, Any]:
    evidence = plan_evidence if isinstance(plan_evidence, Mapping) else {}
    des_attached_by_plan: dict[str, bool] = {}
    no_service_level_by_plan: dict[str, float | None] = {}
    excluded_sites_by_plan: dict[str, list[str]] = {}
    excluded_site_ratio_by_plan: dict[str, float | None] = {}
    union_excluded: set[str] = set()
    sites_total_max = 0
    for plan_id in plan_ids:
        item = evidence.get(plan_id)
        item = item if isinstance(item, Mapping) else {}
        des_attached_by_plan[plan_id] = bool(item.get("des_attached"))
        no_service_level_by_plan[plan_id] = _num(item.get("no_service_level"))
        overlay = item.get("des_overlay")
        overlay = overlay if isinstance(overlay, Mapping) else {}
        excluded = sorted({str(x) for x in (overlay.get("excluded_site_ids") or [])})
        included = {str(x) for x in (overlay.get("included_site_ids") or [])}
        total = len(excluded) + len(included)
        excluded_sites_by_plan[plan_id] = excluded
        excluded_site_ratio_by_plan[plan_id] = (
            round(len(excluded) / total, 6) if total else None
        )
        union_excluded.update(excluded)
        sites_total_max = max(sites_total_max, total)
    ratios = [v for v in excluded_site_ratio_by_plan.values() if v is not None]
    return {
        "des_attached_by_plan": des_attached_by_plan,
        "no_service_level_by_plan": no_service_level_by_plan,
        "excluded_sites_by_plan": excluded_sites_by_plan,
        "excluded_site_ratio_by_plan": excluded_site_ratio_by_plan,
        "excluded_site_ids": sorted(union_excluded),
        "excluded_site_count": len(union_excluded),
        "sites_total_max": sites_total_max,
        "excluded_site_ratio_max": max(ratios) if ratios else None,
    }


def extract_executive_facts(
    evidence: Mapping[str, Any], thresholds: ExecutiveThresholds
) -> dict[str, Any]:
    """把输入证据确定性归一为中性事实字典（所有数值均直接引用输入，不做任何估算）。"""
    if not isinstance(evidence, Mapping):
        raise ExecutiveGovernanceError(ERR_EVIDENCE_INVALID, "evidence 必须是对象")
    gap_report = evidence.get("gap_report")
    if not isinstance(gap_report, Mapping):
        raise ExecutiveGovernanceError(
            ERR_GAP_REPORT_INVALID, "evidence.gap_report 必须是对象（FinancialGapReport.as_dict()）"
        )
    cards = gap_report.get("cards")
    if not isinstance(cards, (list, tuple)) or not cards:
        raise ExecutiveGovernanceError(
            ERR_GAP_REPORT_INVALID, "gap_report.cards 必须是非空数组（至少 1 套方案权衡卡）"
        )

    plan_metrics = [_plan_metrics_from_card(card) for card in cards if isinstance(card, Mapping)]
    if not plan_metrics:
        raise ExecutiveGovernanceError(ERR_GAP_REPORT_INVALID, "gap_report.cards 中没有可用的方案权衡卡")

    plans_payload = evidence.get("plans")
    by_id: dict[str, Mapping[str, Any]] = {}
    if isinstance(plans_payload, (list, tuple)):
        for item in plans_payload:
            if isinstance(item, Mapping) and str(item.get("plan_id") or ""):
                by_id[str(item["plan_id"])] = item
    overlay_keys = (
        "revenue_cny",
        "gross_profit_cny",
        "working_capital_cny",
        "working_capital_cost_cny",
        "otif_p10",
        "otif_p50",
        "otif_p90",
        "ttr_p90_days",
    )
    for metric in plan_metrics:
        payload = by_id.get(metric["plan_id"])
        if payload is None:
            continue
        for key in overlay_keys:
            value = _num(payload.get(key))
            if value is not None:
                metric[key] = value
        if metric["kpi_publishable"] is None and payload.get("kpi_publishable") is not None:
            metric["kpi_publishable"] = bool(payload.get("kpi_publishable"))
        if not metric["kpi_gate_reason"]:
            metric["kpi_gate_reason"] = str(payload.get("kpi_gate_reason") or "")
        if isinstance(payload.get("caliber_gaps"), Mapping):
            metric["caliber_gaps"] = dict(payload["caliber_gaps"])

    plan_ids = [metric["plan_id"] for metric in plan_metrics]
    otif_values = [m["otif_p10"] for m in plan_metrics if m["otif_p10"] is not None]
    ttr_values = [m["ttr_p90_days"] for m in plan_metrics if m["ttr_p90_days"] is not None]
    assumption = _normalize_assumption(evidence.get("assumption"))
    applied = assumption["applied_assumptions"] if assumption else []
    conflicts = assumption["merge_conflicts"] if assumption else []

    kpi_unpublishable = [
        m["plan_id"] for m in plan_metrics if m["kpi_publishable"] is not True
    ]
    gap_unpublishable = [
        m["plan_id"] for m in plan_metrics if m["gap_publishable"] is not True
    ]
    plan_evidence_facts = _plan_evidence_facts(evidence.get("plan_evidence"), plan_ids)
    des_attached = plan_evidence_facts["des_attached_by_plan"]
    plans_without_des = [pid for pid in plan_ids if not des_attached.get(pid)]

    facts: dict[str, Any] = {
        "plan_count": len(plan_metrics),
        "plan_ids": plan_ids,
        "plan_metrics": plan_metrics,
        "otif_p10_min": min(otif_values) if otif_values else None,
        "otif_p10_max": max(otif_values) if otif_values else None,
        "ttr_p90_days_max": max(ttr_values) if ttr_values else None,
        "missing_otif_plan_ids": [m["plan_id"] for m in plan_metrics if m["otif_p10"] is None],
        "gap_exceeded_metrics": _gap_exceeded_metrics(cards),
        "assumption_present": assumption is not None,
        "assumption_set_id": assumption["assumption_set_id"] if assumption else None,
        "assumption_name": assumption["name"] if assumption else "",
        "assumption_version_hash": assumption["version_hash"] if assumption else None,
        "assumption_confirmed": bool(assumption["confirmed"]) if assumption else False,
        "applied_assumption_count": len(applied),
        "applied_assumptions": applied,
        "merge_conflict_count": len(conflicts),
        "merge_conflicts": conflicts,
        "extreme_multipliers": _extreme_multipliers(applied, thresholds.extreme_multiplier_deviation),
        "extreme_multiplier_threshold": float(thresholds.extreme_multiplier_deviation),
        "kpi_unpublishable_plan_ids": kpi_unpublishable,
        "kpi_gate_reasons": {
            m["plan_id"]: m["kpi_gate_reason"] for m in plan_metrics if m["kpi_publishable"] is not True
        },
        "gap_unpublishable_plan_ids": gap_unpublishable,
        "gap_gate_reasons": {
            m["plan_id"]: m["gap_gate_reason"] for m in plan_metrics if m["gap_publishable"] is not True
        },
        "plans_with_des_count": len(plan_ids) - len(plans_without_des),
        "plans_without_des_count": len(plans_without_des),
        "plans_without_des_ids": plans_without_des,
        "min_otif_p10_threshold": float(thresholds.min_otif_p10),
        "max_ttr_p90_days_threshold": float(thresholds.max_ttr_p90_days),
        "max_excluded_site_ratio_threshold": float(thresholds.max_excluded_site_ratio),
        "baseline_plan_id": str(gap_report.get("baseline_plan_id") or "") or None,
        "notes": _as_str_list(gap_report.get("notes")),
    }
    facts.update(plan_evidence_facts)
    return facts


def build_executive_evidence_slices(
    facts: Mapping[str, Any]
) -> tuple[dict[AgentRoleId, MappingProxyType[str, Any]], list[RoleIsolationAudit]]:
    """按角色白名单切分 4 份只读切片并生成不可篡改哈希审计（镜像 isolation.py 口径）。"""
    slices: dict[AgentRoleId, MappingProxyType[str, Any]] = {}
    audits: list[RoleIsolationAudit] = []
    for role_id, spec in _ROLE_SPECS.items():
        allowed = list(spec["allowed_fields"])
        sub = {key: facts[key] for key in allowed if key in facts}
        canon_bytes = json.dumps(sub, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        slices[role_id] = MappingProxyType(sub)
        audits.append(
            RoleIsolationAudit(
                role_id=role_id,
                role_title=str(spec["role_title"]),
                objective=str(spec["objective"]),
                allowed_fields=allowed,
                blocked_fields=list(spec["blocked_fields"]),
                slice_sha256=hashlib.sha256(canon_bytes).hexdigest(),
                slice_bytes=len(canon_bytes),
                snapshot_preview={key: sub[key] for key in allowed[:4] if key in sub},
            )
        )
    return slices, audits


# ---------------------------------------------------------------------------
# 四个确定性角色（各自只消费本角色只读切片，互不调用、无共享记忆）
# ---------------------------------------------------------------------------


def _pct(value: float | None) -> str:
    return "无口径" if value is None else f"{value * 100:.2f}%"


def run_executive_knowledge_expander(slice_data: Mapping[str, Any]) -> list[KnowledgeInsight]:
    """模块一（知识拓展）：仅基于结构轮廓给出跨层管理洞察，不接触门禁结论。"""
    insights: list[KnowledgeInsight] = []
    excluded_count = int(slice_data.get("excluded_site_count") or 0)
    if excluded_count > 0:
        ratio = slice_data.get("excluded_site_ratio_max")
        ratio_text = "比例未知" if ratio is None else f"最高关站比例 {float(ratio) * 100:.1f}%"
        ids = "、".join(_as_str_list(slice_data.get("excluded_site_ids"))[:6])
        insights.append(
            KnowledgeInsight(
                insight_id="KI_SITE_CONCENTRATION",
                title="关站后的网络集中度与备份通道",
                domain_tag="网络韧性",
                mechanism_explanation=(
                    f"本次方案共关闭 {excluded_count} 座站点（{ratio_text}），剩余节点承担全部流量；"
                    "节点越少，单点中断被放大为全网交付事故的概率越高。"
                ),
                candidate_levers=[
                    "为保留站点配置跨区备份调拨路径",
                    "对关闭站点保留可快速重启的产能与库存预案",
                    "对关键客户绑定双仓发货策略",
                ],
                applicable_evidence=f"关闭站点：{ids}",
            )
        )
    plan_count = int(slice_data.get("plan_count") or 0)
    with_des = int(slice_data.get("plans_with_des_count") or 0)
    if with_des < plan_count:
        insights.append(
            KnowledgeInsight(
                insight_id="KI_PROXY_VS_BAND",
                title="确定性满足率与随机压测置信带的口径差",
                domain_tag="交付风险度量",
                mechanism_explanation=(
                    "网络优化给出的满足率是确定性平均口径，不含需求波动、提前期波动与中断事件；"
                    "只有随机压测的 P10 下界才能作为交付承诺的风险边界。"
                ),
                candidate_levers=[
                    "对拟承诺方案补做随机压测并以 P10 作为对内考核下界",
                    "把 P10 与目标的差距纳入安全库存寻参输入",
                ],
                applicable_evidence=f"{plan_count} 套方案中 {with_des} 套已完成随机压测",
            )
        )
    applied_count = int(slice_data.get("applied_assumption_count") or 0)
    if applied_count > 0:
        insights.append(
            KnowledgeInsight(
                insight_id="KI_ASSUMPTION_TRACEABILITY",
                title="假设驱动的决策可追溯性",
                domain_tag="治理",
                mechanism_explanation=(
                    f"本次结论由 {applied_count} 条已登记商业假设驱动；把假设与结论绑定留痕，"
                    "可在下轮复盘时区分是假设变了还是方案变了。"
                ),
                candidate_levers=[
                    "把假设版本哈希写入决策纪要",
                    "对极端假设设置定期复核周期",
                ],
                applicable_evidence=f"已登记假设 {applied_count} 条",
            )
        )
    return insights


def run_executive_anomaly_diagnoser(slice_data: Mapping[str, Any]) -> list[AnomalyFinding]:
    """模块二（异常诊断）：仅基于确定性数值定位异常，数值一律经证据引用指回输入字段。"""
    findings: list[AnomalyFinding] = []
    otif_min = _num(slice_data.get("otif_p10_min"))
    otif_threshold = float(slice_data.get("min_otif_p10_threshold") or 0.0)
    plan_metrics = [
        item for item in (slice_data.get("plan_metrics") or []) if isinstance(item, Mapping)
    ]

    if otif_min is not None and otif_min < otif_threshold:
        severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"] = (
            "CRITICAL" if otif_min < otif_threshold - 0.05 else "HIGH"
        )
        worst = [m["plan_id"] for m in plan_metrics if _num(m.get("otif_p10")) == otif_min]
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_OTIF_P10_FLOOR",
                title="交付风险下界（OTIF P10）低于治理红线",
                severity=severity,
                impact_summary=(
                    f"最差方案的准时交付下界仅 {_pct(otif_min)}，低于红线 {_pct(otif_threshold)}；"
                    "按此方案对外承诺交付将存在违约敞口。"
                ),
                verified_facts=[
                    f"方案 {'、'.join(worst) or '（未定位）'} 的 OTIF P10 = {_pct(otif_min)}",
                    f"治理红线 OTIF P10 ≥ {_pct(otif_threshold)}",
                ],
                hypotheses_to_verify=[
                    "安全库存与提前期缓冲是否覆盖中断场景",
                    "关闭站点后是否存在单点通道依赖",
                ],
                recommended_action="补做随机压测并复核安全库存与备份路径，必要时提高缓冲或保留站点。",
                technical_detail=json.dumps(
                    {"otif_p10_min": otif_min, "threshold": otif_threshold, "worst_plans": worst},
                    ensure_ascii=False,
                ),
                evidence_refs=[
                    AnomalyEvidenceReference(
                        evidence_id="EV_OTIF_P10_MIN",
                        source_field="otif_p10_min",
                        observed_value=otif_min,
                        interpretation="各方案 OTIF P10（随机压测下界）的最小值，直接取自确定性计算结果",
                    ),
                    AnomalyEvidenceReference(
                        evidence_id="EV_OTIF_P10_THRESHOLD",
                        source_field="min_otif_p10_threshold",
                        observed_value=otif_threshold,
                        interpretation="治理红线阈值（配置项，不参与业务计算）",
                    ),
                ],
            )
        )

    ttr_max = _num(slice_data.get("ttr_p90_days_max"))
    ttr_threshold = float(slice_data.get("max_ttr_p90_days_threshold") or 0.0)
    if ttr_max is not None and ttr_max > ttr_threshold:
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_TTR_P90_CEILING",
                title="补货恢复时间（TTR P90）超出容忍上限",
                severity="HIGH",
                impact_summary=(
                    f"最差方案的恢复时间 P90 为 {ttr_max:.2f} 天，超出上限 {ttr_threshold:.2f} 天；"
                    "中断后恢复窗口过长将直接侵蚀交付承诺。"
                ),
                verified_facts=[
                    f"TTR P90 最大值 = {ttr_max:.2f} 天",
                    f"容忍上限 = {ttr_threshold:.2f} 天",
                ],
                hypotheses_to_verify=[
                    "恢复时间是否由单点关站或断供场景主导",
                    "备货与替代产能是否可在恢复窗口内启用",
                ],
                recommended_action="复核中断场景的恢复路径与备货策略，必要时补充替代产能或备份通道。",
                technical_detail=json.dumps(
                    {"ttr_p90_days_max": ttr_max, "threshold": ttr_threshold}, ensure_ascii=False
                ),
                evidence_refs=[
                    AnomalyEvidenceReference(
                        evidence_id="EV_TTR_P90_MAX",
                        source_field="ttr_p90_days_max",
                        observed_value=ttr_max,
                        interpretation="各方案 TTR P90 的最大值，直接取自随机压测结果",
                    ),
                    AnomalyEvidenceReference(
                        evidence_id="EV_TTR_THRESHOLD",
                        source_field="max_ttr_p90_days_threshold",
                        observed_value=ttr_threshold,
                        interpretation="治理红线阈值（配置项）",
                    ),
                ],
            )
        )

    exceeded = [
        item for item in (slice_data.get("gap_exceeded_metrics") or []) if isinstance(item, Mapping)
    ]
    if exceeded:
        facts_text = [
            (
                f"方案 {item.get('plan_id')} 的{item.get('label')}："
                f"实际 {_num(item.get('actual'))}，目标 {_num(item.get('target'))}，"
                f"缺口 {_num(item.get('shortfall'))}"
            )
            for item in exceeded[:6]
        ]
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_AOP_GAP",
                title="AOP 目标存在未达标指标",
                severity="HIGH",
                impact_summary=f"共 {len(exceeded)} 项指标未达 AOP 目标，方案尚不能支撑经营目标承诺。",
                verified_facts=facts_text,
                hypotheses_to_verify=[
                    "缺口主要来自需求口径、成本结构还是库存策略",
                    "缺口是否可通过参数寻优在现有网络内收敛",
                ],
                recommended_action="按缺口最大的指标优先复核对应口径与策略，必要时补充备选方案对比。",
                technical_detail=json.dumps(exceeded[:6], ensure_ascii=False, default=str),
                evidence_refs=[
                    AnomalyEvidenceReference(
                        evidence_id="EV_GAP_EXCEEDED",
                        source_field="gap_exceeded_metrics",
                        observed_value=exceeded,
                        interpretation="未达标指标条目明细（逐条数值见 verified_facts）",
                    )
                ],
            )
        )

    missing_otif = _as_str_list(slice_data.get("missing_otif_plan_ids"))
    if missing_otif:
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_OTIF_CALIBER_MISSING",
                title="部分方案缺少交付风险下界口径",
                severity="MEDIUM",
                impact_summary=(
                    f"方案 {'、'.join(missing_otif)} 没有 OTIF P10 口径，"
                    "只能用网络优化的确定性满足率代理，无法给出交付承诺的风险边界。"
                ),
                verified_facts=[f"缺少 OTIF P10 口径的方案：{'、'.join(missing_otif)}"],
                hypotheses_to_verify=["是否已发起随机压测但结果尚未回填"],
                recommended_action="对上述方案补做随机压测，或在结论中显式标注交付口径残缺。",
                technical_detail=json.dumps({"missing_otif_plan_ids": missing_otif}, ensure_ascii=False),
                evidence_refs=[
                    AnomalyEvidenceReference(
                        evidence_id="EV_MISSING_OTIF",
                        source_field="missing_otif_plan_ids",
                        observed_value=missing_otif,
                        interpretation="OTIF P10 口径缺失的方案清单",
                    )
                ],
            )
        )
    return findings


def run_executive_compliance_auditor(
    slice_data: Mapping[str, Any], thresholds: ExecutiveThresholds
) -> list[ComplianceCheckItem]:
    """模块三（规则合规）：双门禁与发布红线核查（统一三段式业务语言；双门禁严格分离）。"""
    checks: list[ComplianceCheckItem] = []

    present = bool(slice_data.get("assumption_present"))
    confirmed = bool(slice_data.get("assumption_confirmed"))
    version_hash = str(slice_data.get("assumption_version_hash") or "")
    c1_status = "PASS" if (present and confirmed) else "CHALLENGE"
    if not present:
        observed_c1 = "未登记任何商业假设台账"
    elif confirmed:
        observed_c1 = "已确认（假设集版本已锁定）"
    else:
        observed_c1 = "未确认（草稿态）"
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_ASSUMPTION_CONFIRMED",
            rule_name="商业假设台账确认态",
            status=c1_status,
            when_triggered="当结论所依据的商业假设台账尚未完成确认（草稿态），或未登记任何假设台账时触发。",
            system_action="将本次结论标记为草稿态并列为放行前必答质询项，禁止作为正式经营承诺对外引用。",
            field_guidance="在假设台账中逐条复核后完成确认；若结论确实不依赖任何商业假设，请登记“无附加假设”并确认。",
            observed_value_text=observed_c1,
            threshold_text="正式结论须基于已确认的假设集版本",
            mandatory_challenge=(c1_status == "CHALLENGE"),
            technical_detail=(
                f"assumption_present={present}, confirmed={confirmed}, version_hash={version_hash}"
            ),
        )
    )

    kpi_unpublishable = _as_str_list(slice_data.get("kpi_unpublishable_plan_ids"))
    c2_status = "CHALLENGE" if kpi_unpublishable else "PASS"
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_KPI_PUBLISHABLE",
            rule_name="方案 KPI 发布门禁",
            status=c2_status,
            when_triggered="当任一方案的 KPI 发布门禁未通过或未单独判定时触发。",
            system_action="禁止将该方案的 KPI 数值对外发布或写入正式经营报告，仅可在内部讨论使用。",
            field_guidance="查看门禁原因并补齐缺失口径（如候选解未单独跑门禁、仿真 P&L 未自洽）后重跑。",
            observed_value_text=(
                f"{len(kpi_unpublishable)} 套方案未通过 KPI 门禁（{'、'.join(kpi_unpublishable)}）"
                if kpi_unpublishable
                else "全部方案 KPI 门禁通过"
            ),
            threshold_text="对外发布要求全部方案 KPI 门禁通过",
            mandatory_challenge=(c2_status == "CHALLENGE"),
            technical_detail=json.dumps(
                dict(slice_data.get("kpi_gate_reasons") or {}), ensure_ascii=False
            ),
        )
    )

    gap_unpublishable = _as_str_list(slice_data.get("gap_unpublishable_plan_ids"))
    c3_status = "CHALLENGE" if gap_unpublishable else "PASS"
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_GAP_PUBLISHABLE",
            rule_name="经营缺口发布门禁（与 KPI 门禁相互独立）",
            status=c3_status,
            when_triggered="当任一方案的经营缺口口径残缺（如缺收入、库存资金占用或 OTIF 下界）导致缺口结论不可发布时触发。",
            system_action="缺口结论仅供内部参考，不得作为正式经营缺口结论发布；本门禁与 KPI 门禁各自独立判定。",
            field_guidance="补齐缺失口径（收入、库存资金占用或 OTIF 下界）后重跑缺口评估。",
            observed_value_text=(
                f"{len(gap_unpublishable)} 套方案缺口结论不可发布（{'、'.join(gap_unpublishable)}）"
                if gap_unpublishable
                else "全部方案缺口结论可发布"
            ),
            threshold_text="正式缺口结论要求口径齐备",
            mandatory_challenge=(c3_status == "CHALLENGE"),
            technical_detail=json.dumps(
                dict(slice_data.get("gap_gate_reasons") or {}), ensure_ascii=False
            ),
        )
    )

    without_des = _as_str_list(slice_data.get("plans_without_des_ids"))
    c4_status = "CHALLENGE" if without_des else "PASS"
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_DES_EVIDENCE",
            rule_name="交付风险随机压测证据",
            status=c4_status,
            when_triggered="当方案未附带随机压测结果、仅以网络优化的确定性满足率作为交付口径时触发。",
            system_action="提示该方案交付风险下界缺失，列为放行前必答质询项。",
            field_guidance="对该方案发起网络优化→随机压测的桥接压测，并以 P10 下界作为交付风险口径。",
            observed_value_text=(
                f"{len(without_des)} 套方案缺少随机压测（{'、'.join(without_des)}）"
                if without_des
                else "全部方案均已附带随机压测"
            ),
            threshold_text="对外承诺交付须以随机压测 P10 下界为口径",
            mandatory_challenge=(c4_status == "CHALLENGE"),
            technical_detail=json.dumps({"plans_without_des": without_des}, ensure_ascii=False),
        )
    )

    otif_min = _num(slice_data.get("otif_p10_min"))
    min_otif = float(thresholds.min_otif_p10)
    if otif_min is None:
        c5_status = "WARN"
        observed_c5 = "无 OTIF P10 口径"
    elif otif_min < min_otif:
        c5_status = "CHALLENGE"
        observed_c5 = f"最低 {_pct(otif_min)}"
    else:
        c5_status = "PASS"
        observed_c5 = f"最低 {_pct(otif_min)}"
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_OTIF_FLOOR",
            rule_name="交付风险下界红线",
            status=c5_status,
            when_triggered=f"当任一方案的准时交付下界低于治理红线（{min_otif * 100:.0f}%）时触发；无口径时降级为提醒。",
            system_action="对未达标方案发出交付违约预警并列为放行前必答质询项。",
            field_guidance="复核安全库存、断供与提前期波动；必要时增加备份调拨路径或保留站点。",
            observed_value_text=observed_c5,
            threshold_text=f"OTIF P10 ≥ {min_otif * 100:.1f}%",
            mandatory_challenge=(c5_status == "CHALLENGE"),
            technical_detail=f"otif_p10_min={otif_min}, min_otif_p10={min_otif}",
        )
    )

    ttr_max = _num(slice_data.get("ttr_p90_days_max"))
    max_ttr = float(thresholds.max_ttr_p90_days)
    c6_status = "WARN" if (ttr_max is not None and ttr_max > max_ttr) else "PASS"
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_TTR_CEILING",
            rule_name="中断恢复时间上限",
            status=c6_status,
            when_triggered=f"当任一方案的恢复时间 P90 超过容忍上限（{max_ttr:.0f} 天）时触发提醒。",
            system_action="提示恢复窗口过长，提醒在决策纪要中记录接受理由。",
            field_guidance="复核中断场景的恢复路径、备货与替代产能。",
            observed_value_text="无口径" if ttr_max is None else f"最长 {ttr_max:.2f} 天",
            threshold_text=f"TTR P90 ≤ {max_ttr:.0f} 天",
            mandatory_challenge=False,
            technical_detail=f"ttr_p90_days_max={ttr_max}, max_ttr_p90_days={max_ttr}",
        )
    )
    return checks


def run_executive_premise_falsifier(slice_data: Mapping[str, Any]) -> list[PremiseChallenge]:
    """模块四（对抗式前提证伪）：专职攻击结论依赖的脆弱前提，全部为必答质询。"""
    challenges: list[PremiseChallenge] = []

    present = bool(slice_data.get("assumption_present"))
    confirmed = bool(slice_data.get("assumption_confirmed"))
    if not (present and confirmed):
        challenges.append(
            PremiseChallenge(
                challenge_id="PREM_DRAFT_LEDGER",
                title="草稿态假设集被当作决策依据",
                severity="HIGH",
                implicit_assumption="当前结论可以在商业假设尚未确认的草稿态下直接用于经营决策。",
                falsification_evidence=(
                    "未登记任何商业假设台账，结论所依赖的商业前提完全不可追溯。"
                    if not present
                    else "假设集仍处于未确认草稿态，台账内容可能被继续修订，结论数值会随之变化。"
                ),
                failure_consequence="决策依据的假设在执行前被修改，导致已批准方案与实际执行口径不一致，责任无法追溯。",
                suggested_experiment="先在台账中完成逐条确认并锁定版本哈希，再用同一版本重跑结论比对差异。",
                suggested_nav_target="studio",
                question_for_owner="在假设集确认前，本结论是否仅作为内部讨论稿？由谁在确认后复核结论差异？",
                technical_detail=f"assumption_present={present}, confirmed={confirmed}",
            )
        )

    without_des = _as_str_list(slice_data.get("plans_without_des_ids"))
    if without_des:
        proxy = dict(slice_data.get("no_service_level_by_plan") or {})
        proxy_text = "、".join(
            f"{pid}={_pct(_num(proxy.get(pid)))}" for pid in without_des[:4]
        )
        challenges.append(
            PremiseChallenge(
                challenge_id="PREM_PROXY_OTIF",
                title="以确定性满足率代理交付风险下界",
                severity="HIGH",
                implicit_assumption="网络优化的确定性满足率可以代表交付承诺的风险边界。",
                falsification_evidence=(
                    f"方案 {'、'.join(without_des)} 未附带随机压测，仅有确定性满足率代理"
                    f"（{proxy_text or '无代理数值'}）；代理口径不含需求波动、提前期波动与中断事件。"
                ),
                failure_consequence="按代理口径承诺交付后，在波动与中断场景下实际准时率低于承诺，引发违约与客户流失。",
                suggested_experiment="对上述方案发起随机压测，比较 P10 下界与代理满足率的差距。",
                suggested_nav_target="des",
                question_for_owner="在补做随机压测前，是否接受以代理口径作为交付承诺依据？",
                technical_detail=json.dumps({"no_service_level_by_plan": proxy}, ensure_ascii=False),
            )
        )

    excluded_ids = _as_str_list(slice_data.get("excluded_site_ids"))
    ratio_max = _num(slice_data.get("excluded_site_ratio_max"))
    ratio_threshold = float(slice_data.get("max_excluded_site_ratio_threshold") or 0.0)
    if excluded_ids:
        otif_min = _num(slice_data.get("otif_p10_min"))
        otif_threshold = float(slice_data.get("min_otif_p10_threshold") or 0.0)
        ratio_text = "比例未知" if ratio_max is None else f"最高关站比例 {ratio_max * 100:.1f}%"
        severity: Literal["CRITICAL", "HIGH", "MEDIUM"] = (
            "CRITICAL" if (ratio_max is not None and ratio_max > ratio_threshold) else "HIGH"
        )
        challenges.append(
            PremiseChallenge(
                challenge_id="PREM_SINGLE_POINT_CLOSURE",
                title="高单点关站/断供放大交付风险下界",
                severity=severity,
                implicit_assumption="关闭站点后剩余网络仍能在中断场景下维持交付下界。",
                falsification_evidence=(
                    f"方案关闭 {len(excluded_ids)} 座站点（{'、'.join(excluded_ids[:6])}，{ratio_text}）；"
                    f"OTIF P10 下界 {_pct(otif_min)}（红线 {_pct(otif_threshold)}）。"
                ),
                failure_consequence="任一保留站点或通道中断将直接放大为全网交付事故，且可能没有可切换的备份路径。",
                suggested_experiment="对关闭站点方案做单点中断敏感性压测（逐站断供/关站），观察 OTIF P10 与恢复时间变化。",
                suggested_nav_target="des",
                question_for_owner="是否为保留站点准备了备份通道与快速重启预案？关站比例是否已按红线复核？",
                technical_detail=json.dumps(
                    {
                        "excluded_site_ids": excluded_ids,
                        "excluded_site_ratio_by_plan": dict(
                            slice_data.get("excluded_site_ratio_by_plan") or {}
                        ),
                        "max_excluded_site_ratio_threshold": ratio_threshold,
                    },
                    ensure_ascii=False,
                ),
            )
        )

    extremes = [
        item for item in (slice_data.get("extreme_multipliers") or []) if isinstance(item, Mapping)
    ]
    if extremes:
        threshold = float(slice_data.get("extreme_multiplier_threshold") or 0.0)
        samples = "、".join(
            f"{item.get('field')}@{item.get('label')}={item.get('value')}" for item in extremes[:4]
        )
        challenges.append(
            PremiseChallenge(
                challenge_id="PREM_EXTREME_MULTIPLIER",
                title="极端乘子假设缺少成立证据",
                severity="HIGH",
                implicit_assumption="台账中大幅偏离基准的乘子假设可以按登记值直接成立。",
                falsification_evidence=(
                    f"共 {len(extremes)} 条乘子假设偏离基准 1.0 达到或超过 {threshold * 100:.0f}%"
                    f"（或取值非正），示例：{samples}。"
                ),
                failure_consequence="若极端假设不成立，结论的方向性判断可能反转，方案选择随之失效。",
                suggested_experiment="对每条极端假设做上下界敏感性重算，确认结论在假设区间内是否稳健。",
                suggested_nav_target="studio",
                question_for_owner="这些极端假设的证据来源是什么？由谁对假设成立负责？",
                technical_detail=json.dumps(extremes[:8], ensure_ascii=False, default=str),
            )
        )

    conflict_count = int(slice_data.get("merge_conflict_count") or 0)
    if conflict_count > 0:
        conflicts = [
            item for item in (slice_data.get("merge_conflicts") or []) if isinstance(item, Mapping)
        ]
        fields = "、".join(
            str(item.get("field") or item.get("detail") or "未标注字段") for item in conflicts[:4]
        )
        challenges.append(
            PremiseChallenge(
                challenge_id="PREM_MERGE_CONFLICT",
                title="台账底座与策略变体存在合并冲突",
                severity="HIGH",
                implicit_assumption="台账底座与策略变体的合并结果符合决策人预期。",
                falsification_evidence=f"存在 {conflict_count} 处合并冲突（{fields}），变体覆盖了台账同字段取值。",
                failure_consequence="实际执行的商业假设与台账登记不一致，事后无法复盘归因。",
                suggested_experiment="逐条确认冲突字段应以台账还是变体为准，并在台账中固化结论。",
                suggested_nav_target="studio",
                question_for_owner="冲突字段最终以哪一方为准？是否已回写台账？",
                technical_detail=json.dumps(conflicts[:8], ensure_ascii=False, default=str),
            )
        )
    return challenges


# ---------------------------------------------------------------------------
# 编排（只质询、不硬否决；不修改任何输入）
# ---------------------------------------------------------------------------


def _mandatory_from_compliance(checks: Sequence[ComplianceCheckItem]) -> list[MandatoryChallengeItem]:
    items: list[MandatoryChallengeItem] = []
    for check in checks:
        if not check.mandatory_challenge:
            continue
        items.append(
            MandatoryChallengeItem(
                challenge_id=f"MC_{check.rule_id}",
                source_role="compliance_auditor",
                source_label=check.rule_name,
                severity="HIGH",
                title=check.rule_name,
                summary=check.system_action,
                question=f"请就「{check.rule_name}」给出回应：{check.observed_value_text}",
                suggested_action=check.field_guidance,
            )
        )
    return items


def _mandatory_from_premises(challenges: Sequence[PremiseChallenge]) -> list[MandatoryChallengeItem]:
    items: list[MandatoryChallengeItem] = []
    for challenge in challenges:
        if not challenge.mandatory_challenge:
            continue
        items.append(
            MandatoryChallengeItem(
                challenge_id=f"MC_{challenge.challenge_id}",
                source_role="premise_falsifier",
                source_label="对抗式前提证伪",
                severity=challenge.severity,
                title=challenge.title,
                summary=challenge.failure_consequence,
                question=challenge.question_for_owner,
                suggested_action=challenge.suggested_experiment,
            )
        )
    return items


def _resolve_thresholds(thresholds: Any) -> ExecutiveThresholds:
    if thresholds is None:
        return ExecutiveThresholds()
    if isinstance(thresholds, ExecutiveThresholds):
        return thresholds
    if isinstance(thresholds, Mapping):
        try:
            return ExecutiveThresholds(**dict(thresholds))
        except Exception as exc:  # noqa: BLE001 - 统一按 fail-closed 归一
            raise ExecutiveGovernanceError(
                ERR_THRESHOLDS_INVALID, f"thresholds 非法：{exc}"
            ) from exc
    raise ExecutiveGovernanceError(ERR_THRESHOLDS_INVALID, "thresholds 必须是对象或省略")


def run_executive_governance_review(
    evidence: Mapping[str, Any],
    *,
    thresholds: Any = None,
) -> ExecutiveReviewPacket:
    """四角色独立运行 → 汇总强制质询 → 门控状态（只质询、不硬否决；不修改任何输入）。

    ``evidence`` 会被深拷贝后再读取，调用方传入的结构在调用前后逐字节不变。
    """
    resolved = _resolve_thresholds(thresholds)
    if not isinstance(evidence, Mapping):
        raise ExecutiveGovernanceError(ERR_EVIDENCE_INVALID, "evidence 必须是对象")
    snapshot = copy.deepcopy(dict(evidence))
    facts = extract_executive_facts(snapshot, resolved)
    slices, audits = build_executive_evidence_slices(facts)

    insights = run_executive_knowledge_expander(slices["knowledge_expander"])
    anomalies = run_executive_anomaly_diagnoser(slices["anomaly_diagnoser"])
    checks = run_executive_compliance_auditor(slices["compliance_auditor"], resolved)
    premises = run_executive_premise_falsifier(slices["premise_falsifier"])

    mandatory = _mandatory_from_compliance(checks) + _mandatory_from_premises(premises)
    warn_count = sum(1 for check in checks if check.status == "WARN")
    if mandatory:
        gate_status: Literal["CLEAR", "CHALLENGE_REQUIRED"] = "CHALLENGE_REQUIRED"
        gate_label = "存在必答质询，需决策人逐项回应后方可放行"
        blocking_reason = "共 {} 项必答质询待回应：{}".format(
            len(mandatory), "、".join(item.title for item in mandatory[:5])
        )
    else:
        gate_status = "CLEAR"
        gate_label = "未触发必答质询"
        blocking_reason = "无"

    gate_summary = GovernanceGateSummary(
        gate_status=gate_status,
        gate_label=gate_label,
        mandatory_count=len(mandatory),
        warn_count=warn_count,
        anomaly_count=len(anomalies),
        blocking_reason=blocking_reason,
        non_veto_statement=NON_VETO_STATEMENT,
    )

    confirmed = bool(facts["assumption_confirmed"])
    canon = json.dumps(facts, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    notes = list(facts.get("notes") or [])
    if not confirmed:
        notes.append("假设集未确认：本报告为草稿态，不得作为正式经营承诺依据。")
    return ExecutiveReviewPacket(
        review_id=f"EXREV_{uuid4().hex[:12].upper()}",
        created_at=datetime.now(timezone.utc).isoformat(),
        draft=not confirmed,
        assumption_set_confirmed=confirmed,
        thresholds=resolved,
        evidence_sha256=hashlib.sha256(canon).hexdigest(),
        gate_summary=gate_summary,
        isolation_audits=audits,
        anomalies=anomalies,
        compliance_checks=checks,
        premise_challenges=premises,
        knowledge_insights=insights,
        mandatory_challenges=mandatory,
        notes=notes,
    )


__all__ = [
    "ERR_EVIDENCE_INVALID",
    "ERR_GAP_REPORT_INVALID",
    "ERR_THRESHOLDS_INVALID",
    "EXECUTIVE_ENGINE_VERSION",
    "NON_VETO_STATEMENT",
    "NO_MUTATION_STATEMENT",
    "ExecutiveGovernanceError",
    "ExecutiveReviewPacket",
    "ExecutiveThresholds",
    "build_executive_evidence_slices",
    "extract_executive_facts",
    "run_executive_anomaly_diagnoser",
    "run_executive_compliance_auditor",
    "run_executive_governance_review",
    "run_executive_knowledge_expander",
    "run_executive_premise_falsifier",
]
