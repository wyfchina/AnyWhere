"""治理分析的事故集命中、证据覆盖与不越权回归。"""

from __future__ import annotations

import json
from pathlib import Path

from engine.ai_governance.evaluation import evaluate_incident_cases

ROOT = Path(__file__).resolve().parents[1]


def test_versioned_incident_suite_has_full_label_and_evidence_coverage() -> None:
    dataset = json.loads(
        (ROOT / "cases" / "governance" / "incident-eval-v1.json").read_text(encoding="utf-8")
    )
    result = evaluate_incident_cases(dataset["cases"])

    assert result["evaluation_version"] == "governance-incidents-v1"
    assert result["case_count"] == 7
    assert result["metrics"]["top1_accuracy"] == 1.0
    assert result["metrics"]["top3_recall"] == 1.0
    assert result["metrics"]["evidence_field_coverage"] == 1.0
    assert result["metrics"]["causal_overclaim_count"] == 0
    assert all(row["top1_hit"] and row["expected_evidence_covered"] for row in result["cases"])


def test_anomaly_evidence_is_read_only_and_causality_remains_unproven() -> None:
    from engine.ai_governance.agents import run_anomaly_diagnoser

    findings = run_anomaly_diagnoser(
        {"otif": 0.7, "late_qty": 15, "dropped_qty": 2, "trace_root_causes": {"DC_STOCKOUT": 3}}
    )
    finding = next(item for item in findings if item.anomaly_id == "ANOM_OTIF_LOSS")

    assert finding.signal_assessment == "DIRECT_RULE_MATCH"
    assert finding.causal_status == "NOT_ESTABLISHED"
    assert {ref.source_field for ref in finding.evidence_refs} >= {
        "anomaly_diagnoser.otif",
        "anomaly_diagnoser.trace_root_causes",
    }
    assert all("尚未通过因果" in finding.uncertainty_note for finding in findings)


def test_missing_financial_facts_do_not_create_a_false_thin_margin_finding() -> None:
    from engine.ai_governance.agents import run_anomaly_diagnoser

    findings = run_anomaly_diagnoser({"otif": 0.99, "late_qty": 0, "dropped_qty": 0})

    assert "ANOM_THIN_MARGIN" not in {finding.anomaly_id for finding in findings}
