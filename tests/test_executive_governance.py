"""Phase 4 / 4.3：高管分权式 AI 质询管线单测（确定性规则、零 LLM 估算、输入不可变）。"""

from __future__ import annotations

import copy
import hashlib
import json

import pytest

from engine.ai_governance.executive import (
    ERR_GAP_REPORT_INVALID,
    ERR_THRESHOLDS_INVALID,
    ExecutiveGovernanceError,
    ExecutiveThresholds,
    build_executive_evidence_slices,
    extract_executive_facts,
    run_executive_governance_review,
)
from engine.no.postprocess.financial_gap import (
    AopTarget,
    PlanFinancials,
    evaluate_financial_gap,
)
from engine.no.postprocess.job_financials import plan_financials_payload

TARGET = AopTarget(
    revenue_cny=1_000_000.0,
    gross_profit_cny=200_000.0,
    working_capital_cny=500_000.0,
    otif_ratio=0.95,
)


def _plan(
    plan_id: str,
    *,
    revenue: float = 1_050_000.0,
    gross_profit: float = 210_000.0,
    working_capital: float = 480_000.0,
    working_capital_cost: float = 9_600.0,
    otif_p10: float | None = 0.96,
    ttr_p90_days: float | None = 12.0,
    kpi_publishable: bool | None = True,
    kpi_gate_reason: str = "已通过 KPI 发布门禁",
    caliber_gaps: dict[str, str] | None = None,
) -> PlanFinancials:
    return PlanFinancials(
        plan_id=plan_id,
        label=f"方案 {plan_id}",
        revenue_cny=revenue,
        gross_profit_cny=gross_profit,
        working_capital_cny=working_capital,
        working_capital_cost_cny=working_capital_cost,
        otif_p10=otif_p10,
        otif_p50=None if otif_p10 is None else min(1.0, otif_p10 + 0.02),
        otif_p90=None if otif_p10 is None else min(1.0, otif_p10 + 0.03),
        ttr_p90_days=ttr_p90_days,
        cost_structure={"transport_cost_cny": 120_000.0, "carrying_cost_cny": 9_600.0},
        caliber_gaps=dict(caliber_gaps or {}),
        kpi_publishable=kpi_publishable,
        kpi_gate_reason=kpi_gate_reason,
    )


def _evidence(
    plans: list[PlanFinancials],
    *,
    assumption: dict | None = None,
    plan_evidence: dict | None = None,
    confirmed: bool = False,
) -> dict:
    report = evaluate_financial_gap(TARGET, plans, assumption_set_confirmed=confirmed)
    return {
        "gap_report": report.as_dict(),
        "plans": [plan_financials_payload(plan) for plan in plans],
        "assumption": assumption,
        "plan_evidence": plan_evidence or {},
    }


def _confirmed_assumption(**overrides) -> dict:
    block = {
        "assumption_set_id": "AS_0001",
        "name": "2027 AOP 假设集",
        "version_hash": "p423-assumption-v2:abc123",
        "confirmed": True,
        "applied_assumptions": [
            {
                "assumption_type": "RAW_MATERIAL_PRICE",
                "scope": "GLOBAL",
                "target_id": "",
                "field": "raw_material_price_multiplier",
                "value": 1.05,
                "effect": "OVERLAY",
                "source_table": "business_assumption_raw_material_prices",
                "note": "",
            }
        ],
        "merge_conflicts": [],
    }
    block.update(overrides)
    return block


def _des_attached(plan_ids: list[str], *, excluded: list[str] | None = None) -> dict:
    out: dict = {}
    for plan_id in plan_ids:
        out[plan_id] = {
            "des_attached": True,
            "no_service_level": 0.99,
            "otif_band": {"p10": 0.96, "p50": 0.98, "p90": 0.99},
            "ttr_band": {"p90_days": 12.0},
            "des_overlay": {
                "included_site_ids": ["DC_EAST", "DC_SOUTH", "PLT_NORTH"],
                "excluded_site_ids": list(excluded or []),
            },
        }
    return out


# ---------------------------------------------------------------------------
# 角色隔离与审计
# ---------------------------------------------------------------------------


def test_four_roles_isolated_with_hash_audit() -> None:
    evidence = _evidence([_plan("P1")], assumption=_confirmed_assumption())
    facts = extract_executive_facts(evidence, ExecutiveThresholds())
    slices, audits = build_executive_evidence_slices(facts)

    assert set(slices) == {
        "knowledge_expander",
        "anomaly_diagnoser",
        "compliance_auditor",
        "premise_falsifier",
    }
    assert len(audits) == 4
    for role_id, spec_audit in zip(slices, audits, strict=True):
        slice_data = slices[role_id]
        # 只读切片：写入必须被拒绝
        with pytest.raises(TypeError):
            slice_data["plan_count"] = 999  # type: ignore[index]
        canon = json.dumps(
            dict(slice_data), ensure_ascii=False, sort_keys=True, default=str
        ).encode("utf-8")
        assert spec_audit.slice_sha256 == hashlib.sha256(canon).hexdigest()
        assert spec_audit.slice_bytes == len(canon)
        for blocked in spec_audit.blocked_fields:
            assert blocked not in slice_data


def test_role_slices_do_not_leak_gate_or_metric_fields() -> None:
    evidence = _evidence([_plan("P1")], assumption=_confirmed_assumption())
    facts = extract_executive_facts(evidence, ExecutiveThresholds())
    slices, _audits = build_executive_evidence_slices(facts)

    # 知识拓展不得看到门禁结论与方案明细数值
    assert "kpi_unpublishable_plan_ids" not in slices["knowledge_expander"]
    assert "plan_metrics" not in slices["knowledge_expander"]
    # 前提证伪不得看到门禁原因与方案明细
    assert "kpi_gate_reasons" not in slices["premise_falsifier"]
    assert "gap_gate_reasons" not in slices["premise_falsifier"]
    assert "plan_metrics" not in slices["premise_falsifier"]
    # 异常诊断不得看到假设确认态与合并冲突
    assert "assumption_confirmed" not in slices["anomaly_diagnoser"]
    assert "merge_conflicts" not in slices["anomaly_diagnoser"]


# ---------------------------------------------------------------------------
# 重点质询项覆盖
# ---------------------------------------------------------------------------


def test_draft_assumption_set_triggers_mandatory_challenge() -> None:
    evidence = _evidence(
        [_plan("P1")],
        assumption=_confirmed_assumption(confirmed=False),
        plan_evidence=_des_attached(["P1"]),
    )
    packet = run_executive_governance_review(evidence)

    assert packet.draft is True
    assert packet.assumption_set_confirmed is False
    rule = next(c for c in packet.compliance_checks if c.rule_id == "COMP_ASSUMPTION_CONFIRMED")
    assert rule.status == "CHALLENGE"
    assert rule.mandatory_challenge is True
    assert any(c.challenge_id == "PREM_DRAFT_LEDGER" for c in packet.premise_challenges)
    assert packet.gate_summary.gate_status == "CHALLENGE_REQUIRED"
    assert any("草稿态" in note for note in packet.notes)


def test_missing_assumption_ledger_is_challenged() -> None:
    evidence = _evidence([_plan("P1")], assumption=None, plan_evidence=_des_attached(["P1"]))
    packet = run_executive_governance_review(evidence)

    rule = next(c for c in packet.compliance_checks if c.rule_id == "COMP_ASSUMPTION_CONFIRMED")
    assert rule.status == "CHALLENGE"
    assert "未登记" in rule.observed_value_text
    assert any(c.challenge_id == "PREM_DRAFT_LEDGER" for c in packet.premise_challenges)


def test_kpi_and_gap_gates_reported_separately() -> None:
    # KPI 门禁不通过、缺口门禁通过
    kpi_blocked = _evidence(
        [_plan("P1", kpi_publishable=False, kpi_gate_reason="仿真 P&L 未自洽")],
        assumption=_confirmed_assumption(),
        plan_evidence=_des_attached(["P1"]),
    )
    packet = run_executive_governance_review(kpi_blocked)
    kpi_rule = next(c for c in packet.compliance_checks if c.rule_id == "COMP_KPI_PUBLISHABLE")
    gap_rule = next(c for c in packet.compliance_checks if c.rule_id == "COMP_GAP_PUBLISHABLE")
    assert kpi_rule.status == "CHALLENGE"
    assert gap_rule.status == "PASS"
    assert "P1" in kpi_rule.observed_value_text

    # 缺口门禁不通过、KPI 门禁通过（口径残缺只走 gap 门禁）
    gap_blocked = _evidence(
        [
            _plan(
                "P1",
                otif_p10=None,
                caliber_gaps={"otif_ratio": "未附带随机压测，缺 OTIF 下界"},
            )
        ],
        assumption=_confirmed_assumption(),
        plan_evidence=_des_attached(["P1"]),
    )
    packet2 = run_executive_governance_review(gap_blocked)
    kpi_rule2 = next(c for c in packet2.compliance_checks if c.rule_id == "COMP_KPI_PUBLISHABLE")
    gap_rule2 = next(c for c in packet2.compliance_checks if c.rule_id == "COMP_GAP_PUBLISHABLE")
    assert kpi_rule2.status == "PASS"
    assert gap_rule2.status == "CHALLENGE"
    assert "P1" in gap_rule2.observed_value_text


def test_kpi_gate_none_is_treated_as_unpublishable() -> None:
    evidence = _evidence(
        [_plan("P1", kpi_publishable=None, kpi_gate_reason="候选解未单独执行 KPI 门禁")],
        assumption=_confirmed_assumption(),
        plan_evidence=_des_attached(["P1"]),
    )
    packet = run_executive_governance_review(evidence)
    rule = next(c for c in packet.compliance_checks if c.rule_id == "COMP_KPI_PUBLISHABLE")
    assert rule.status == "CHALLENGE"
    assert rule.mandatory_challenge is True


def test_missing_des_stress_test_triggers_proxy_challenge() -> None:
    evidence = _evidence(
        [_plan("P1")],
        assumption=_confirmed_assumption(),
        plan_evidence={
            "P1": {
                "des_attached": False,
                "no_service_level": 0.97,
                "des_overlay": None,
            }
        },
    )
    packet = run_executive_governance_review(evidence)

    rule = next(c for c in packet.compliance_checks if c.rule_id == "COMP_DES_EVIDENCE")
    assert rule.status == "CHALLENGE"
    assert rule.mandatory_challenge is True
    proxy = next(c for c in packet.premise_challenges if c.challenge_id == "PREM_PROXY_OTIF")
    assert "P1" in proxy.falsification_evidence
    assert proxy.mandatory_challenge is True


def test_single_point_closure_extreme_multiplier_and_merge_conflict() -> None:
    assumption = _confirmed_assumption(
        applied_assumptions=[
            {
                "assumption_type": "DEMAND_CHANGE",
                "scope": "GLOBAL",
                "target_id": "",
                "field": "demand_multiplier",
                "value": 1.45,
                "effect": "OVERLAY",
                "source_table": "business_assumptions",
                "note": "",
            },
            {
                "assumption_type": "TARIFF_RATE",
                "scope": "GLOBAL",
                "target_id": "",
                "field": "tariff_multiplier",
                "value": 0.0,
                "effect": "OVERLAY",
                "source_table": "business_assumptions",
                "note": "",
            },
        ],
        merge_conflicts=[
            {"field": "objective_mode", "ledger_value": "MIN_COST", "variant_value": "MAX_PROFIT"}
        ],
    )
    evidence = _evidence(
        [_plan("P1")],
        assumption=assumption,
        plan_evidence=_des_attached(["P1"], excluded=["DC_WEST", "DC_NORTH"]),
    )
    packet = run_executive_governance_review(evidence)

    ids = {c.challenge_id for c in packet.premise_challenges}
    assert {"PREM_SINGLE_POINT_CLOSURE", "PREM_EXTREME_MULTIPLIER", "PREM_MERGE_CONFLICT"} <= ids
    closure = next(c for c in packet.premise_challenges if c.challenge_id == "PREM_SINGLE_POINT_CLOSURE")
    assert "DC_WEST" in closure.falsification_evidence
    extreme = next(c for c in packet.premise_challenges if c.challenge_id == "PREM_EXTREME_MULTIPLIER")
    assert "demand_multiplier" in extreme.falsification_evidence
    assert "0.0" in extreme.falsification_evidence  # 非正乘子同样被判为极端
    conflict = next(c for c in packet.premise_challenges if c.challenge_id == "PREM_MERGE_CONFLICT")
    assert "objective_mode" in conflict.falsification_evidence
    assert all(c.mandatory_challenge for c in packet.premise_challenges)


def test_otif_floor_anomaly_references_evidence_fields() -> None:
    evidence = _evidence(
        [_plan("P1", otif_p10=0.82)],
        assumption=_confirmed_assumption(),
        plan_evidence=_des_attached(["P1"]),
    )
    packet = run_executive_governance_review(evidence)
    facts = extract_executive_facts(evidence, ExecutiveThresholds())

    anomaly = next(a for a in packet.anomalies if a.anomaly_id == "ANOM_OTIF_P10_FLOOR")
    assert anomaly.severity == "CRITICAL"
    assert anomaly.causal_status == "NOT_ESTABLISHED"
    refs = {ref.source_field: ref for ref in anomaly.evidence_refs}
    assert refs["otif_p10_min"].observed_value == facts["otif_p10_min"] == 0.82
    assert refs["min_otif_p10_threshold"].observed_value == 0.90
    # 数值必须能在输入证据中原样找到（禁止估算）
    assert any(
        plan["plan_id"] == "P1" and plan["otif_p10"] == 0.82
        for plan in evidence["plans"]
    )
    rule = next(c for c in packet.compliance_checks if c.rule_id == "COMP_OTIF_FLOOR")
    assert rule.status == "CHALLENGE"


def test_ttr_ceiling_and_missing_otif_caliber_findings() -> None:
    evidence = _evidence(
        [
            _plan("P1", otif_p10=None, ttr_p90_days=45.0, caliber_gaps={"otif_ratio": "缺 OTIF 下界"}),
        ],
        assumption=_confirmed_assumption(),
        plan_evidence=_des_attached(["P1"]),
    )
    packet = run_executive_governance_review(evidence)
    ids = {a.anomaly_id for a in packet.anomalies}
    assert "ANOM_TTR_P90_CEILING" in ids
    assert "ANOM_OTIF_CALIBER_MISSING" in ids
    ttr_rule = next(c for c in packet.compliance_checks if c.rule_id == "COMP_TTR_CEILING")
    assert ttr_rule.status == "WARN"
    assert ttr_rule.mandatory_challenge is False


def test_aop_gap_metrics_become_anomaly_facts() -> None:
    evidence = _evidence(
        [_plan("P1", gross_profit=120_000.0, revenue=900_000.0)],
        assumption=_confirmed_assumption(),
        plan_evidence=_des_attached(["P1"]),
    )
    packet = run_executive_governance_review(evidence)
    anomaly = next(a for a in packet.anomalies if a.anomaly_id == "ANOM_AOP_GAP")
    assert any("毛利" in fact for fact in anomaly.verified_facts)
    assert anomaly.evidence_refs[0].source_field == "gap_exceeded_metrics"


# ---------------------------------------------------------------------------
# 治理红线：不篡改输入、不覆盖数值、无硬否决
# ---------------------------------------------------------------------------


def test_input_evidence_is_not_mutated() -> None:
    evidence = _evidence(
        [_plan("P1")],
        assumption=_confirmed_assumption(confirmed=False),
        plan_evidence=_des_attached(["P1"], excluded=["DC_WEST"]),
    )
    before = json.dumps(evidence, ensure_ascii=False, sort_keys=True, default=str)
    snapshot = copy.deepcopy(evidence)
    packet = run_executive_governance_review(evidence)
    after = json.dumps(evidence, ensure_ascii=False, sort_keys=True, default=str)

    assert before == after
    assert evidence == snapshot
    # 报告包不携带任何可写回输入的结构
    dumped = packet.model_dump()
    assert "gap_report" not in dumped
    assert "plans" not in dumped


def test_no_hard_veto_and_no_mutation_statements() -> None:
    evidence = _evidence([_plan("P1")], assumption=_confirmed_assumption(confirmed=False))
    packet = run_executive_governance_review(evidence)

    assert "硬否决" in packet.gate_summary.non_veto_statement
    assert packet.gate_summary.released_by is None
    assert "不修改" in packet.no_mutation_statement
    assert "不含任何大模型估算" in packet.no_mutation_statement
    # 强制质询只提问、不给结论
    for item in packet.mandatory_challenges:
        assert item.question
        assert item.source_role in ("compliance_auditor", "premise_falsifier")


def test_every_anomaly_number_is_traceable_to_facts() -> None:
    evidence = _evidence(
        [_plan("P1", otif_p10=0.85, ttr_p90_days=40.0, gross_profit=150_000.0)],
        assumption=_confirmed_assumption(),
        plan_evidence=_des_attached(["P1"], excluded=["DC_WEST"]),
    )
    thresholds = ExecutiveThresholds()
    facts = extract_executive_facts(evidence, thresholds)
    packet = run_executive_governance_review(evidence, thresholds=thresholds)

    assert packet.anomalies
    for anomaly in packet.anomalies:
        assert anomaly.evidence_refs, f"{anomaly.anomaly_id} 缺少证据引用"
        for ref in anomaly.evidence_refs:
            assert ref.source_field in facts
            assert ref.observed_value == facts[ref.source_field]


def test_review_is_deterministic_for_same_evidence() -> None:
    evidence = _evidence(
        [_plan("P1", otif_p10=0.88)],
        assumption=_confirmed_assumption(confirmed=False),
        plan_evidence=_des_attached(["P1"], excluded=["DC_WEST"]),
    )
    first = run_executive_governance_review(evidence)
    second = run_executive_governance_review(evidence)

    assert first.evidence_sha256 == second.evidence_sha256
    assert [(c.rule_id, c.status) for c in first.compliance_checks] == [
        (c.rule_id, c.status) for c in second.compliance_checks
    ]
    assert [c.challenge_id for c in first.premise_challenges] == [
        c.challenge_id for c in second.premise_challenges
    ]
    assert first.gate_summary.gate_status == second.gate_summary.gate_status


def test_all_clear_when_every_gate_passes() -> None:
    evidence = _evidence(
        [_plan("P1")],
        assumption=_confirmed_assumption(),
        plan_evidence=_des_attached(["P1"]),
    )
    packet = run_executive_governance_review(evidence)

    assert packet.draft is False
    assert packet.assumption_set_confirmed is True
    assert packet.mandatory_challenges == []
    assert packet.gate_summary.gate_status == "CLEAR"
    assert packet.gate_summary.mandatory_count == 0
    assert all(c.status == "PASS" for c in packet.compliance_checks)


# ---------------------------------------------------------------------------
# fail-closed
# ---------------------------------------------------------------------------


def test_invalid_evidence_fails_closed() -> None:
    with pytest.raises(ExecutiveGovernanceError) as exc:
        run_executive_governance_review({"plans": []})
    assert exc.value.error_code == ERR_GAP_REPORT_INVALID

    with pytest.raises(ExecutiveGovernanceError) as exc:
        run_executive_governance_review({"gap_report": {"cards": []}})
    assert exc.value.error_code == ERR_GAP_REPORT_INVALID

    with pytest.raises(ExecutiveGovernanceError) as exc:
        run_executive_governance_review("not-a-mapping")  # type: ignore[arg-type]
    assert exc.value.error_code == "EXECUTIVE_EVIDENCE_INVALID"


def test_invalid_thresholds_fail_closed() -> None:
    evidence = _evidence([_plan("P1")], assumption=_confirmed_assumption())
    with pytest.raises(ExecutiveGovernanceError) as exc:
        run_executive_governance_review(evidence, thresholds={"min_otif_p10": 1.5})
    assert exc.value.error_code == ERR_THRESHOLDS_INVALID


def test_dict_valued_multiplier_fields_are_scanned() -> None:
    assumption = _confirmed_assumption(
        applied_assumptions=[
            {
                "assumption_type": "RAW_MATERIAL_PRICE",
                "scope": "BY_RAW_SKU",
                "target_id": "RM_001",
                "field": "raw_material_price_multipliers",
                "value": {"RM_001": 1.02, "RM_002": 1.60},
                "effect": "APPLIED",
                "source_table": "business_assumptions",
                "note": "",
            },
            {
                "assumption_type": "DEMAND_CHANGE",
                "scope": "BY_PERIOD",
                "target_id": "2",
                "field": "period_demand_multipliers",
                "value": {"2": 1.01},
                "effect": "APPLIED",
                "source_table": "business_assumptions",
                "note": "",
            },
        ]
    )
    evidence = _evidence([_plan("P1")], assumption=assumption, plan_evidence=_des_attached(["P1"]))
    packet = run_executive_governance_review(evidence)

    extreme = next(c for c in packet.premise_challenges if c.challenge_id == "PREM_EXTREME_MULTIPLIER")
    assert "RM_002" in extreme.falsification_evidence
    assert "1.6" in extreme.falsification_evidence
    # 1.02 / 1.01 未达默认 20% 偏离阈值，不计入
    assert "1.02" not in extreme.falsification_evidence


def test_extreme_multiplier_threshold_is_configurable() -> None:
    assumption = _confirmed_assumption(
        applied_assumptions=[
            {
                "assumption_type": "DEMAND_CHANGE",
                "scope": "GLOBAL",
                "target_id": "",
                "field": "demand_multiplier",
                "value": 1.10,
                "effect": "OVERLAY",
                "source_table": "business_assumptions",
                "note": "",
            }
        ]
    )
    evidence = _evidence([_plan("P1")], assumption=assumption, plan_evidence=_des_attached(["P1"]))

    default_packet = run_executive_governance_review(evidence)
    assert not any(c.challenge_id == "PREM_EXTREME_MULTIPLIER" for c in default_packet.premise_challenges)

    strict_packet = run_executive_governance_review(
        evidence, thresholds={"extreme_multiplier_deviation": 0.05}
    )
    assert any(c.challenge_id == "PREM_EXTREME_MULTIPLIER" for c in strict_packet.premise_challenges)
