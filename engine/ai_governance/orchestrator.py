"""分权式 AI 治理编排器与非否决门控签批校验器。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from engine.ai_governance.agents import (
    run_anomaly_diagnoser,
    run_compliance_auditor,
    run_knowledge_expander,
    run_premise_falsifier,
)
from engine.ai_governance.contracts import (
    GateSignOffRecord,
    GateSignOffRequest,
    GateStatus,
    GovernanceGateSummary,
    GovernanceReviewPacket,
    GovernanceThresholds,
    MandatoryChallengeItem,
)
from engine.ai_governance.isolation import build_isolated_evidence_slices
from engine.scenario_loader import CaseBundle

_DECISION_LABELS = {
    "APPROVE_WITH_RISK": "确认风险并签批放行",
    "RETURN_FOR_REVISION": "退回修订方案",
    "REQUEST_STRESS_TEST": "暂缓放行，先做压力测试",
}

_GATE_LABELS: dict[GateStatus, str] = {
    "CLEAR": "绿灯畅通（无必答质询，可直接放行）",
    "CHALLENGE_REQUIRED": "触发强制质询（需决策人逐项回应后方可决定放行或退回）",
    "RELEASED_WITH_SIGN_OFF": "已由决策人签署风险确认并放行",
    "RETURNED_FOR_REVISION": "已由决策人签批退回修订",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_governance_review(
    bundle: CaseBundle,
    project_id: str,
    run_id: str,
    run_summary: dict[str, Any],
    run_meta: dict[str, Any],
    baseline_summary: dict[str, Any] | None = None,
    baseline_meta: dict[str, Any] | None = None,
    trace_stats: dict[str, int] | None = None,
    edited_tables: list[str] | None = None,
    benchmark_run_id: str | None = None,
    thresholds: GovernanceThresholds | None = None,
) -> GovernanceReviewPacket:
    """运行四角色严格隔离的 AI 异常诊断、合规审查与对抗式前提证伪。"""
    th = thresholds or GovernanceThresholds()
    slices, audits = build_isolated_evidence_slices(
        bundle=bundle,
        run_summary=run_summary,
        run_meta=run_meta,
        baseline_summary=baseline_summary,
        baseline_meta=baseline_meta,
        trace_stats=trace_stats,
        edited_tables=edited_tables,
    )

    # 四个模块独立运行、互不共享中间状态
    insights = run_knowledge_expander(slices["knowledge_expander"])
    anomalies = run_anomaly_diagnoser(slices["anomaly_diagnoser"])
    compliance_items = run_compliance_auditor(slices["compliance_auditor"], th)
    premise_challenges = run_premise_falsifier(slices["premise_falsifier"])

    # 汇总强制质询清单（仅来自后两者：规则合规 + 对抗式前提证伪）
    mandatory: list[MandatoryChallengeItem] = []
    for item in compliance_items:
        if item.mandatory_challenge:
            mandatory.append(
                MandatoryChallengeItem(
                    challenge_id=item.rule_id,
                    source_role="compliance_auditor",
                    source_label="规则合规红线",
                    severity="CRITICAL" if item.rule_id == "COMP_CONSERVATION_PNL" else "HIGH",
                    title=item.rule_name,
                    summary=f"实测值 {item.observed_value_text}（红线 {item.threshold_text}）",
                    question=item.field_guidance,
                    suggested_action=item.system_action,
                )
            )
    for ch in premise_challenges:
        if ch.mandatory_challenge:
            mandatory.append(
                MandatoryChallengeItem(
                    challenge_id=ch.challenge_id,
                    source_role="premise_falsifier",
                    source_label="对抗式前提证伪",
                    severity=ch.severity,
                    title=ch.title,
                    summary=ch.falsification_evidence,
                    question=ch.question_for_owner,
                    suggested_action=ch.suggested_experiment,
                )
            )

    warn_cnt = sum(1 for c in compliance_items if c.status == "WARN") + sum(
        1 for p in premise_challenges if not p.mandatory_challenge
    )
    high_anom_cnt = sum(1 for a in anomalies if a.severity in {"CRITICAL", "HIGH"})

    gate_status: GateStatus = "CHALLENGE_REQUIRED" if mandatory else "CLEAR"
    if mandatory:
        blocking_reason = (
            f"规则合规与对抗式前提证伪共提出 {len(mandatory)} 项必答质询"
            "（制度只授予质询权而不否决商业决策；请决策人逐项回应后决定放行或退回）。"
        )
    else:
        blocking_reason = "未触发必答质询红线，全部隔离校验通过，可正常放行。"

    gate_summary = GovernanceGateSummary(
        gate_status=gate_status,
        gate_label=_GATE_LABELS[gate_status],
        mandatory_count=len(mandatory),
        warn_count=warn_cnt,
        anomaly_count=high_anom_cnt,
        blocking_reason=blocking_reason,
    )

    return GovernanceReviewPacket(
        review_id=f"GOV_{uuid.uuid4().hex[:10].upper()}",
        project_id=project_id,
        scenario_id=bundle.scenario_id,
        run_id=run_id,
        benchmark_run_id=benchmark_run_id,
        backend=str(run_meta.get("backend", "DES_NATIVE")),
        created_at=_now_iso(),
        thresholds=th,
        gate_summary=gate_summary,
        isolation_audits=audits,
        anomalies=anomalies,
        compliance_checks=compliance_items,
        premise_challenges=premise_challenges,
        knowledge_insights=insights,
        mandatory_challenges=mandatory,
        signoffs=[],
    )


def validate_and_build_signoff(
    review_packet: dict[str, Any],
    req: GateSignOffRequest,
) -> tuple[GateSignOffRecord, GateStatus, str]:
    """校验决策人对强制质询的回应并生成签批留痕记录（绝不对商业判断做硬否决）。"""
    mandatory = list(review_packet.get("mandatory_challenges") or [])
    required_ids = [str(m["challenge_id"]) for m in mandatory]
    provided_map = {r.challenge_id: r for r in req.responses}

    if req.decision == "APPROVE_WITH_RISK" and required_ids:
        missing = [cid for cid in required_ids if cid not in provided_map]
        if missing:
            raise ValueError(
                f"签批放行前须逐项回应全部 {len(required_ids)} 条强制质询（尚缺 {len(missing)} 条: {', '.join(missing[:3])}）"
            )
        if len(req.accepted_risk_statement.strip()) < 2:
            raise ValueError("选择“确认风险并签批放行”时，必须填写明确的失败代价/风险承担声明，保证责权利对等")

    if req.decision == "APPROVE_WITH_RISK":
        new_status: GateStatus = "RELEASED_WITH_SIGN_OFF"
    elif req.decision == "RETURN_FOR_REVISION":
        new_status = "RETURNED_FOR_REVISION"
    else:
        new_status = "CHALLENGE_REQUIRED" if required_ids else "CLEAR"

    record = GateSignOffRecord(
        signoff_id=f"SIGN_{uuid.uuid4().hex[:10].upper()}",
        review_id=str(review_packet["review_id"]),
        decision=req.decision,
        decision_label=_DECISION_LABELS[req.decision],
        decider_name=req.decider_name.strip(),
        decider_role=req.decider_role.strip(),
        rationale=req.rationale.strip(),
        accepted_risk_statement=req.accepted_risk_statement.strip(),
        responses=list(req.responses),
        created_at=_now_iso(),
    )
    return record, new_status, _GATE_LABELS[new_status]
