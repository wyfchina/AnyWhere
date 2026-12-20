"""分权式 AI 异常诊断、规则合规与对抗式前提证伪数据契约（零案例硬编码）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

AgentRoleId = Literal[
    "knowledge_expander",
    "anomaly_diagnoser",
    "compliance_auditor",
    "premise_falsifier",
]

GateStatus = Literal[
    "CLEAR",
    "CHALLENGE_REQUIRED",
    "RELEASED_WITH_SIGN_OFF",
    "RETURNED_FOR_REVISION",
]

SignOffDecision = Literal[
    "APPROVE_WITH_RISK",
    "RETURN_FOR_REVISION",
    "REQUEST_STRESS_TEST",
]


class GovernanceThresholds(BaseModel):
    """企业可配置的治理审查红线与门控阈值。"""

    min_otif: float = Field(default=0.92, ge=0.50, le=1.0)
    max_single_source_cost_share: float = Field(default=0.35, ge=0.05, le=1.0)
    max_line_utilization: float = Field(default=0.85, ge=0.50, le=1.0)
    min_ftl_load_factor: float = Field(default=0.65, ge=0.20, le=1.0)
    min_net_margin_ratio: float = Field(default=0.05, ge=-0.20, le=0.50)
    max_bullwhip_ratio: float = Field(default=1.40, ge=1.0, le=5.0)
    max_dock_wait_minutes: float = Field(default=45.0, ge=5.0, le=360.0)


class RoleIsolationAudit(BaseModel):
    """单智能体上下文隔离审计凭证（证明记忆与证据切片相互隔离）。"""

    role_id: AgentRoleId
    role_title: str
    objective: str
    allowed_fields: list[str]
    blocked_fields: list[str]
    slice_sha256: str
    slice_bytes: int
    snapshot_preview: dict[str, Any] = Field(default_factory=dict)


class KnowledgeInsight(BaseModel):
    """模块一（知识拓展）：网络拓扑触发的跨层管理洞察与缓解抓手。"""

    insight_id: str
    title: str
    domain_tag: str
    mechanism_explanation: str
    candidate_levers: list[str]
    applicable_evidence: str


class AnomalyEvidenceReference(BaseModel):
    """异常结论引用的只读证据切片字段。"""

    evidence_id: str
    source_field: str
    observed_value: Any
    interpretation: str


class AnomalyFinding(BaseModel):
    """模块二（异常诊断）：基于确定性数值与溯源链路的异常定位（严分事实与待核查假设）。"""

    anomaly_id: str
    title: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]
    impact_summary: str
    verified_facts: list[str]
    hypotheses_to_verify: list[str]
    recommended_action: str
    technical_detail: str = ""
    evidence_refs: list["AnomalyEvidenceReference"] = Field(default_factory=list)
    signal_assessment: Literal["DIRECT_RULE_MATCH", "NO_RULE_MATCH"] = "DIRECT_RULE_MATCH"
    causal_status: Literal["NOT_ESTABLISHED"] = "NOT_ESTABLISHED"
    uncertainty_note: str = "指标异常不等于根因已证实；请将假设作为待验证事项处理。"


class ComplianceCheckItem(BaseModel):
    """模块三（规则合规）：制度红线核查（统一采用三段式人话表达）。"""

    rule_id: str
    rule_name: str
    status: Literal["PASS", "WARN", "CHALLENGE"]
    when_triggered: str
    system_action: str
    field_guidance: str
    observed_value_text: str
    threshold_text: str
    mandatory_challenge: bool = False
    technical_detail: str = ""


class PremiseChallenge(BaseModel):
    """模块四（对抗式前提证伪 / 红军）：隐含脆弱前提攻击与反证实验建议。"""

    challenge_id: str
    title: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM"]
    implicit_assumption: str
    falsification_evidence: str
    failure_consequence: str
    suggested_experiment: str
    suggested_nav_target: Literal["des", "sop", "network", "studio", "shopfloor"] = "des"
    question_for_owner: str
    mandatory_challenge: bool = True
    technical_detail: str = ""


class MandatoryChallengeItem(BaseModel):
    """汇总至放行门控前的必答质询清单条目。"""

    challenge_id: str
    source_role: Literal["compliance_auditor", "premise_falsifier"]
    source_label: str
    severity: str
    title: str
    summary: str
    question: str
    suggested_action: str


class GovernanceGateSummary(BaseModel):
    """门控放行状态摘要（严守只质询、不硬否决原则）。"""

    gate_status: GateStatus
    gate_label: str
    mandatory_count: int
    warn_count: int
    anomaly_count: int
    blocking_reason: str
    non_veto_statement: str = (
        "规则合规与对抗式前提证伪仅拥有强制质询权，不对商业决策行使硬否决权；"
        "决策人在逐项回应质询并签署风险承担声明后，即可按商业判断放行或退回修订。"
    )
    released_by: str | None = None
    released_at: str | None = None


class ChallengeResponseItem(BaseModel):
    """决策人对单条强制质询的回应。"""

    challenge_id: str
    stance: Literal["ACCEPT_RISK", "MITIGATE_BEFORE_EXEC", "DISAGREE_WITH_EVIDENCE"]
    response_text: str = Field(min_length=2)


class GateSignOffRequest(BaseModel):
    """人工门控签批提交体。"""

    decision: SignOffDecision
    decider_name: str = Field(min_length=1, max_length=64)
    decider_role: str = Field(default="供应链决策负责人", min_length=1, max_length=64)
    rationale: str = Field(min_length=2, max_length=1000)
    accepted_risk_statement: str = Field(default="", max_length=1000)
    responses: list[ChallengeResponseItem] = Field(default_factory=list)


class GateSignOffRecord(BaseModel):
    """入库留痕的责任签批回执。"""

    signoff_id: str
    review_id: str
    decision: SignOffDecision
    decision_label: str
    decider_name: str
    decider_role: str
    rationale: str
    accepted_risk_statement: str
    responses: list[ChallengeResponseItem]
    created_at: str


class GovernanceReviewPacket(BaseModel):
    """完整四分权审查与门控报告包。"""

    review_id: str
    project_id: str
    scenario_id: str
    run_id: str
    benchmark_run_id: str | None = None
    backend: str
    created_at: str
    governance_engine_version: str = "deterministic-rules-v1"
    explanation_mode: Literal["READ_ONLY_RULE_EXPLANATION"] = "READ_ONLY_RULE_EXPLANATION"
    thresholds: GovernanceThresholds
    gate_summary: GovernanceGateSummary
    isolation_audits: list[RoleIsolationAudit]
    anomalies: list[AnomalyFinding]
    compliance_checks: list[ComplianceCheckItem]
    premise_challenges: list[PremiseChallenge]
    knowledge_insights: list[KnowledgeInsight]
    mandatory_challenges: list[MandatoryChallengeItem]
    signoffs: list[GateSignOffRecord] = Field(default_factory=list)
