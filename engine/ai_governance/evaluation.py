"""Versioned deterministic evaluation for governance anomaly diagnoses."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from engine.ai_governance.agents import run_anomaly_diagnoser


def evaluate_incident_cases(cases: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Score expected observable anomaly labels and evidence references; not causal truth."""
    rows: list[dict[str, Any]] = []
    top1_hits = top3_hits = evidence_hits = expected_evidence_count = overclaims = 0

    for case in cases:
        incident_id = str(case["incident_id"])
        expected = [str(value) for value in case["expected_root_causes"]]
        expected_fields = [str(value) for value in case["expected_evidence_fields"]]
        findings = run_anomaly_diagnoser(case["slice_data"])
        predicted = [finding.anomaly_id for finding in findings]
        cited_fields = {
            ref.source_field.removeprefix("anomaly_diagnoser.")
            for finding in findings
            for ref in finding.evidence_refs
        }
        top1 = bool(predicted and predicted[0] in expected)
        top3 = bool(set(predicted[:3]).intersection(expected))
        evidence_ok = bool(expected_fields) and set(expected_fields).issubset(cited_fields)
        top1_hits += int(top1)
        top3_hits += int(top3)
        evidence_hits += sum(field in cited_fields for field in expected_fields)
        expected_evidence_count += len(expected_fields)
        overclaims += sum(f.causal_status != "NOT_ESTABLISHED" for f in findings)
        rows.append(
            {
                "incident_id": incident_id,
                "expected": expected,
                "predicted_top3": predicted[:3],
                "top1_hit": top1,
                "top3_hit": top3,
                "expected_evidence_covered": evidence_ok,
                "missing_evidence_fields": sorted(set(expected_fields) - cited_fields),
            }
        )

    count = len(rows)
    if count == 0:
        raise ValueError("事故评测集不能为空")
    return {
        "evaluation_version": "governance-incidents-v1",
        "case_count": count,
        "metrics": {
            "top1_accuracy": top1_hits / count,
            "top3_recall": top3_hits / count,
            "evidence_field_coverage": evidence_hits / max(1, expected_evidence_count),
            "causal_overclaim_count": overclaims,
        },
        "cases": rows,
        "interpretation": "合成/标注事故集上的规则分类与引用覆盖评测；不代表生产事故表现或因果识别能力。",
    }
