"""Phase 4 / 4.3：高管决策简报单测（五段内容齐备、双门禁分离、工程细节折叠、导出可用）。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from openpyxl import load_workbook

from engine.ai_governance.executive import run_executive_governance_review
from engine.no.postprocess.executive_brief import (
    ExecutiveBriefError,
    build_executive_brief,
    render_executive_brief_html,
    write_executive_brief_xlsx,
)
from engine.no.postprocess.financial_gap import AopTarget, PlanFinancials, evaluate_financial_gap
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
    gross_profit: float = 210_000.0,
    otif_p10: float | None = 0.96,
    kpi_publishable: bool | None = True,
    kpi_gate_reason: str = "已通过 KPI 发布门禁",
    caliber_gaps: dict[str, str] | None = None,
) -> PlanFinancials:
    return PlanFinancials(
        plan_id=plan_id,
        label=f"方案 {plan_id}",
        revenue_cny=1_050_000.0,
        gross_profit_cny=gross_profit,
        working_capital_cny=480_000.0,
        working_capital_cost_cny=9_600.0,
        otif_p10=otif_p10,
        otif_p50=None if otif_p10 is None else min(1.0, otif_p10 + 0.02),
        otif_p90=None if otif_p10 is None else min(1.0, otif_p10 + 0.03),
        ttr_p90_days=12.0,
        cost_structure={"transport_cost_cny": 120_000.0},
        caliber_gaps=dict(caliber_gaps or {}),
        kpi_publishable=kpi_publishable,
        kpi_gate_reason=kpi_gate_reason,
    )


def _gap(plans: list[PlanFinancials], *, confirmed: bool = True) -> dict:
    return evaluate_financial_gap(TARGET, plans, assumption_set_confirmed=confirmed).as_dict()


def _assumption(confirmed: bool = True) -> dict:
    return {
        "assumption_set_id": "AS_0001",
        "name": "2027 AOP 假设集",
        "version_hash": "p423-assumption-v2:abc123",
        "confirmed": confirmed,
        "applied_assumptions": [
            {
                "assumption_type": "DEMAND_CHANGE",
                "scope": "GLOBAL",
                "target_id": "",
                "field": "demand_multiplier",
                "value": 1.05,
                "effect": "OVERLAY",
                "source_table": "business_assumptions",
                "note": "需求小幅上修",
            }
        ],
        "merge_conflicts": [],
    }


def _evidence(plan_ids: list[str], *, des_attached: bool = True) -> dict:
    return {
        plan_id: {
            "des_attached": des_attached,
            "no_job_id": f"job-no-{plan_id}",
            "des_job_id": f"job-des-{plan_id}" if des_attached else None,
            "iteration": None,
            "no_service_level": 0.99,
            "des_overlay": {
                "included_site_ids": ["DC_EAST", "DC_SOUTH"],
                "excluded_site_ids": ["DC_WEST"],
            }
            if des_attached
            else None,
        }
        for plan_id in plan_ids
    }


def _build(plans: list[PlanFinancials], *, confirmed: bool = True, **kwargs):
    gap = _gap(plans, confirmed=confirmed)
    evidence = {
        "gap_report": gap,
        "plans": [plan_financials_payload(plan) for plan in plans],
        "assumption": _assumption(confirmed),
        "plan_evidence": _evidence([plan.plan_id for plan in plans]),
    }
    packet = run_executive_governance_review(evidence)
    return build_executive_brief(
        gap,
        plans=evidence["plans"],
        assumption=evidence["assumption"],
        plan_evidence=evidence["plan_evidence"],
        governance=packet.model_dump(),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# 结构与内容
# ---------------------------------------------------------------------------


def test_brief_contains_all_required_sections() -> None:
    brief = _build([_plan("P1"), _plan("P2", gross_profit=180_000.0)])
    data = brief.as_dict()

    assert data["assumption_summary"]["assumption_set_id"] == "AS_0001"
    assert data["assumption_summary"]["version_hash"] == "p423-assumption-v2:abc123"
    assert data["assumption_summary"]["confirmed_text"] == "已确认"
    assert len(data["plan_cards"]) == 2
    assert data["ai_challenges"]["available"] is True
    assert data["dual_gates"]["separation_statement"]
    assert data["recommendation"]["rule"]
    assert data["appendix"]["gate_reasons"]["kpi"]
    # 结构化 JSON 可序列化
    json.dumps(data, ensure_ascii=False, default=str)


def test_plan_card_splits_working_capital_and_cost() -> None:
    brief = _build([_plan("P1")])
    head = brief.plan_cards[0]["headline"]

    assert head["working_capital_cny"] == 480_000.0
    assert head["working_capital_cost_cny"] == 9_600.0
    assert head["working_capital_text"] != head["working_capital_cost_text"]
    assert head["gross_profit_cny"] == 210_000.0
    assert head["otif_p10"] == 0.96
    assert head["ttr_p90_days"] == 12.0
    assert brief.plan_cards[0]["actions"]


def test_waterfall_separates_additive_and_non_additive() -> None:
    brief = _build([_plan("P1", gross_profit=120_000.0)])
    rows = brief.plan_cards[0]["waterfall"]

    additive = [row for row in rows if row["additive"]]
    non_additive = [row for row in rows if not row["additive"]]
    assert additive and non_additive
    assert all("不计入" in row["additive_text"] for row in non_additive)
    total = brief.plan_cards[0]["waterfall_total_cny"]
    assert total == pytest.approx(sum(row["amount"] for row in additive))


def test_brief_does_not_recompute_business_numbers() -> None:
    plans = [_plan("P1", gross_profit=123_456.0, otif_p10=0.93)]
    gap = _gap(plans)
    brief = build_executive_brief(
        gap,
        plans=[plan_financials_payload(plan) for plan in plans],
        assumption=_assumption(),
        plan_evidence=_evidence(["P1"]),
    )
    head = brief.plan_cards[0]["headline"]
    assert head["gross_profit_cny"] == 123_456.0
    assert head["otif_p10"] == 0.93
    assert brief.plan_cards[0]["waterfall_total_cny"] == gap["cards"][0]["waterfall_total_cny"]


# ---------------------------------------------------------------------------
# 双门禁：严格分离、绝不美化
# ---------------------------------------------------------------------------


def test_dual_gates_are_separated_and_never_beautified() -> None:
    # KPI 门禁阻断、缺口门禁通过
    brief = _build([_plan("P1", kpi_publishable=False, kpi_gate_reason="仿真 P&L 未自洽")])
    gates = brief.plan_cards[0]["gates"]
    assert gates["kpi"]["state"] == "BLOCKED"
    assert gates["kpi"]["text"] == "不可发布"
    assert gates["kpi"]["blocking"] is True
    assert "未自洽" in gates["kpi"]["reason"]
    assert gates["gap"]["state"] == "PUBLISHABLE"
    assert brief.dual_gates["kpi"]["all_publishable"] is False
    assert brief.dual_gates["gap"]["all_publishable"] is True
    assert brief.dual_gates["kpi"]["blocked_plan_ids"] == ["P1"]
    # 不可发布方案不得进入推荐
    assert brief.recommendation["recommended_plan_id"] is None
    assert "双门禁" in brief.recommendation["basis"]

    html_text = render_executive_brief_html(brief)
    assert "不可发布" in html_text
    assert "仿真 P&amp;L 未自洽" in html_text or "仿真 P&L 未自洽" in html_text


def test_gap_gate_blocked_while_kpi_gate_passes() -> None:
    brief = _build(
        [
            _plan(
                "P1",
                otif_p10=None,
                caliber_gaps={"otif_ratio": "未附带随机压测，缺 OTIF 下界"},
            )
        ]
    )
    gates = brief.plan_cards[0]["gates"]
    assert gates["kpi"]["state"] == "PUBLISHABLE"
    assert gates["gap"]["state"] == "BLOCKED"
    assert brief.dual_gates["gap"]["blocked_plan_ids"] == ["P1"]
    assert brief.recommendation["recommended_plan_id"] is None


def test_kpi_gate_undecided_is_not_silently_publishable() -> None:
    brief = _build([_plan("P1", kpi_publishable=None, kpi_gate_reason="候选解未单独执行 KPI 门禁")])
    gate = brief.plan_cards[0]["gates"]["kpi"]
    assert gate["state"] == "UNDECIDED"
    assert gate["text"] == "未判定"
    assert gate["blocking"] is True
    assert gate["reason"]


def test_recommendation_is_deterministic_among_eligible_plans() -> None:
    brief = _build([_plan("P1", gross_profit=180_000.0), _plan("P2", gross_profit=260_000.0)])
    assert brief.recommendation["recommended_plan_id"] == "P2"
    assert brief.recommendation["eligible_plan_ids"] == ["P1", "P2"]
    assert "不构成商业决策" in brief.recommendation["disclaimer"]


# ---------------------------------------------------------------------------
# 草稿态与工程细节折叠
# ---------------------------------------------------------------------------


def test_draft_banner_when_assumption_unconfirmed() -> None:
    brief = _build([_plan("P1")], confirmed=False)
    assert brief.draft is True
    assert brief.assumption_set_confirmed is False
    html_text = render_executive_brief_html(brief)
    assert "草稿态" in html_text
    assert "不得作为正式经营承诺依据" in html_text


def test_forced_draft_for_stateless_sandbox() -> None:
    plans = [_plan("P1")]
    gap = _gap(plans, confirmed=True)
    brief = build_executive_brief(
        gap,
        plans=[plan_financials_payload(plan) for plan in plans],
        assumption=_assumption(True),
        plan_evidence=_evidence(["P1"]),
        forced_draft=True,
    )
    assert brief.draft is True
    assert brief.assumption_set_confirmed is False
    assert any("草稿态" in note for note in brief.notes)


def test_engineering_details_are_folded_into_appendix() -> None:
    brief = _build([_plan("P1")])
    html_text = render_executive_brief_html(brief)
    front, _, appendix = html_text.partition("附表：工程细节")
    front_visible = re.sub(r"<details>.*?</details>", "", front, flags=re.S)
    folded = re.findall(r"<details>.*?</details>", front, flags=re.S)

    assert folded  # 假设哈希等工程细节在正文内以折叠块呈现
    assert "job-no-P1" not in front
    assert "job-no-P1" in appendix
    assert "p423-assumption-v2:abc123" not in front_visible
    assert any("p423-assumption-v2:abc123" in block for block in folded)
    # 前台可见区不堆砌布尔判定式与变量名
    assert "kpi_publishable" not in front_visible
    assert "gap_publishable" not in front_visible
    assert "otif_p10" not in front_visible


def test_ai_challenges_rendered_with_non_veto_statement() -> None:
    brief = _build([_plan("P1", otif_p10=0.82, kpi_publishable=False)])
    html_text = render_executive_brief_html(brief)

    assert brief.ai_challenges["mandatory"]
    assert "硬否决" in brief.ai_challenges["non_veto_statement"]
    assert "不修改" in brief.ai_challenges["no_mutation_statement"]
    assert "必答质询" in html_text
    assert "前提挑战" in html_text
    assert "不修改任何输入表" in html_text


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------


def test_xlsx_check_package_sheets_and_rows(tmp_path: Path) -> None:
    brief = _build(
        [
            _plan("P1", gross_profit=180_000.0),
            _plan("P2", kpi_publishable=False, kpi_gate_reason="仿真 P&L 未自洽"),
        ]
    )
    out = write_executive_brief_xlsx(brief, tmp_path / "brief.xlsx")
    assert out.is_file()

    wb = load_workbook(out)
    assert wb.sheetnames == [
        "简报摘要",
        "方案权衡卡",
        "缺口瀑布",
        "双门禁",
        "AI质询",
        "假设台账",
        "工程附表",
    ]
    cards = wb["方案权衡卡"]
    headers = [cell.value for cell in cards[1]]
    assert "库存资金占用" in headers
    assert "营运资金成本" in headers
    assert cards.max_row == 3

    gates = wb["双门禁"]
    gate_rows = [[cell.value for cell in row] for row in gates.iter_rows(min_row=2)]
    assert any(row[1] == "不可发布" for row in gate_rows)
    assert any(row[3] == "可发布" for row in gate_rows)

    wf = wb["缺口瀑布"]
    wf_rows = [[cell.value for cell in row] for row in wf.iter_rows(min_row=2)]
    assert any(row[4] == "否（非可加）" for row in wf_rows)

    appendix = wb["工程附表"]
    values = [row[0].value for row in appendix.iter_rows(min_row=2)]
    assert any(str(value).endswith(".no_job_id") for value in values)


def test_html_is_self_contained() -> None:
    brief = _build([_plan("P1")])
    html_text = render_executive_brief_html(brief)
    assert html_text.startswith("<!DOCTYPE html>")
    assert "<style>" in html_text
    assert "http://" not in html_text.split("<style>")[0]


def test_invalid_gap_report_fails_closed() -> None:
    with pytest.raises(ExecutiveBriefError) as exc:
        build_executive_brief({"cards": []})
    assert exc.value.error_code == "BRIEF_GAP_REPORT_INVALID"

    with pytest.raises(ExecutiveBriefError):
        build_executive_brief("not-a-mapping")  # type: ignore[arg-type]
