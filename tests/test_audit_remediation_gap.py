"""第三方独立审计修复 v1 单测：P0-1 / P0-2 / P1-1 / P1-2（财务缺口与高管简报口径）。

覆盖口径（全部为**新增**用例，不改动任何既有断言）：

* P0-1 财务表空单元格 / 非有限值一律拒绝（绝不按 0 跳过），真实 0 值与有效负值合法；
* P0-2 无毛利口径（无任何可加段）时瀑布可加合计返回 ``None``，绝不退化为 ``¥0``；
  真实毛利缺口恰为 0.0 时仍返回 0.0；
* P1-1 已设目标但存在未判定项 / 口径残缺时禁止宣称「达标」与「维持方案」
  （``STATUS_INCOMPLETE`` + judged/total 计数 + 「待补齐口径」优先）；
* P1-2 零 WACC 备用估值（inventory + unit_values）支持 ``period_days`` 时间加权平均，
  同期间天数矛盾 / 非正 / 缺失一律 fail-closed。

本文件不依赖任何案例包（零案例硬编码），也不触碰 ``output/project.sqlite``。
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from openpyxl import load_workbook

from engine.no.contracts import NoPlanResult, NoRunConfig
from engine.no.postprocess.executive_brief import (
    build_executive_brief,
    render_executive_brief_html,
    write_executive_brief_xlsx,
)
from engine.no.postprocess.financial_gap import (
    JUDGE_CALIBER_GAP,
    JUDGE_DATA_MISSING,
    JUDGE_JUDGED,
    JUDGE_NOT_TARGETED,
    METRIC_GROSS_PROFIT,
    METRIC_OTIF,
    METRIC_REVENUE,
    METRIC_WORKING_CAPITAL,
    STATUS_GAP_EXCEEDED,
    STATUS_INCOMPLETE,
    STATUS_ON_TRACK,
    STATUS_UNKNOWN,
    AopTarget,
    PlanFinancials,
    evaluate_financial_gap,
    plan_financials_from_no_result,
)
from engine.no.postprocess.job_financials import plan_financials_payload
from engine.no.postprocess.path_reconstructor import PathReconstruction

# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _result(
    tables: dict[str, pd.DataFrame],
    *,
    kpi_publishable: bool = True,
    cost_breakdown: dict[str, float] | None = None,
    objective_mode: str = "MIN_COST",
) -> NoPlanResult:
    return NoPlanResult(
        status="OPTIMAL",
        solver="HIGHS",
        is_mip=True,
        elapsed_seconds=1.0,
        mip_gap=0.0,
        objective_total=100.0,
        cost_breakdown={} if cost_breakdown is None else dict(cost_breakdown),
        objective_check_delta=0.0,
        tables=tables,
        diagnostics=(),
        assumptions=(),
        warnings=(),
        modules=(),
        config=NoRunConfig(objective_mode=objective_mode),
        input_fingerprint="in",
        config_fingerprint="cfg",
        output_fingerprint="out",
        kpi_publishable=kpi_publishable,
        kpi_gate_reason="",
    )


def _revenue_frame(**overrides: object) -> pd.DataFrame:
    row: dict[str, object] = {
        "customer_id": "C1",
        "sku_id": "S1",
        "period": "M1",
        "qty": 10.0,
        "selling_price_cny": 100.0,
        "unit_cost_cny": 60.0,
        "revenue_cny": 1000.0,
        "gross_profit_cny": 400.0,
        "note": "",
    }
    row.update(overrides)
    return pd.DataFrame([row])


def _working_capital_frame(**overrides: object) -> pd.DataFrame:
    row: dict[str, object] = {
        "site_id": "DC1",
        "sku_id": "S1",
        "period": "M1",
        "ending_qty": 10.0,
        "unit_value_cny": 60.0,
        "wacc_annual_rate": 0.08,
        "period_days": 30,
        "working_capital_cost_cny": 3.95,
    }
    row.update(overrides)
    return pd.DataFrame([row])


def _metric(card_metrics: tuple, metric: str):
    return next(item for item in card_metrics if item.metric == metric)


def _plan(plan_id: str = "P1", **kwargs: object) -> PlanFinancials:
    return PlanFinancials(plan_id=plan_id, **kwargs)  # type: ignore[arg-type]


def _assumption(confirmed: bool = True) -> dict:
    return {
        "assumption_set_id": "AS_0001",
        "name": "2027 AOP 假设集",
        "version_hash": "audit-v1:abc123",
        "confirmed": confirmed,
        "applied_assumptions": [],
        "merge_conflicts": [],
    }


def _plan_evidence(plan_ids: list[str]) -> dict:
    return {
        plan_id: {
            "des_attached": True,
            "no_job_id": f"job-no-{plan_id}",
            "des_job_id": f"job-des-{plan_id}",
            "iteration": None,
            "no_service_level": 0.99,
            "des_overlay": None,
        }
        for plan_id in plan_ids
    }


def _brief(target: AopTarget, plans: list[PlanFinancials]):
    gap = evaluate_financial_gap(target, plans, assumption_set_confirmed=True).as_dict()
    return build_executive_brief(
        gap,
        plans=[plan_financials_payload(plan) for plan in plans],
        assumption=_assumption(True),
        plan_evidence=_plan_evidence([plan.plan_id for plan in plans]),
    )


# ---------------------------------------------------------------------------
# P0-1：财务表空单元格 / 非有限值阻断（绝不按 0 跳过）
# ---------------------------------------------------------------------------


def test_p01_all_empty_revenue_cells_block_instead_of_zero() -> None:
    """收入列整列为空 → 拒绝聚合，登记表名 / 列名 / 行数 / 首个出错行号，并阻断发布。"""
    frame = pd.DataFrame(
        [
            {**_revenue_frame().iloc[0].to_dict(), "revenue_cny": None},
            {**_revenue_frame().iloc[0].to_dict(), "customer_id": "C2", "revenue_cny": float("nan")},
        ]
    )

    plan = plan_financials_from_no_result(_result({"revenue": frame}), plan_id="P1")

    assert plan.revenue_cny is None  # 绝不按 0 跳过
    reason = plan.caliber_gaps[METRIC_REVENUE]
    assert "revenue" in reason
    assert "revenue_cny" in reason
    assert "2 行" in reason
    assert "首个出错行号 1" in reason

    card = evaluate_financial_gap(AopTarget(revenue_cny=1000.0), [plan]).cards[0]
    assert card.gap_publishable is False
    assert "revenue_cny" in card.gap_gate_reason
    assert card.kpi_publishable is True  # 既有 KPI 门禁结论不被改写


def test_p01_non_finite_revenue_blocks() -> None:
    frame = _revenue_frame(revenue_cny=float("inf"))

    plan = plan_financials_from_no_result(_result({"revenue": frame}), plan_id="P1")

    assert plan.revenue_cny is None
    assert "非有限值" in plan.caliber_gaps[METRIC_REVENUE]


def test_p01_partial_period_inventory_empty_cells_block() -> None:
    """部分期库存空单元格 → 整口径 fail-closed（不得只按有值期间求平均）。"""
    frame = pd.DataFrame(
        [
            {"site_id": "DC1", "sku_id": "S1", "period": "M1", "ending_qty": 10.0},
            {"site_id": "DC1", "sku_id": "S1", "period": "M2", "ending_qty": None},
        ]
    )

    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "inventory": frame}),
        plan_id="P1",
        unit_values={"S1": 60.0},
    )

    assert plan.working_capital_cny is None
    reason = plan.caliber_gaps[METRIC_WORKING_CAPITAL]
    assert "inventory" in reason
    assert "ending_qty" in reason
    assert "首个出错行号 2" in reason


def test_p01_real_zero_values_are_legal() -> None:
    """真实 0 值是合法业务事实，不得被当成缺失阻断。"""
    plan = plan_financials_from_no_result(
        _result(
            {
                "revenue": _revenue_frame(revenue_cny=0.0),
                "working_capital": _working_capital_frame(
                    ending_qty=0.0, unit_value_cny=0.0, working_capital_cost_cny=0.0
                ),
            }
        ),
        plan_id="P1",
    )

    assert plan.revenue_cny == pytest.approx(0.0)
    assert plan.working_capital_cny == pytest.approx(0.0)
    assert plan.working_capital_cost_cny == pytest.approx(0.0)
    assert METRIC_REVENUE not in plan.caliber_gaps
    assert METRIC_WORKING_CAPITAL not in plan.caliber_gaps


def test_p01_valid_negative_values_are_legal() -> None:
    """有效负值（如负利润、负营运资金成本）是合法业务事实，不得阻断。"""
    reconstruction = PathReconstruction(
        path_detail=pd.DataFrame([{"path_id": 1, "profit_cny": -50.0, "revenue_cny": 1000.0}]),
        gross_margin=pd.DataFrame(),
        product_profitability=pd.DataFrame(),
        destination_profitability=pd.DataFrame(),
        notes=(),
    )

    plan = plan_financials_from_no_result(
        _result(
            {
                "revenue": _revenue_frame(),
                "working_capital": _working_capital_frame(working_capital_cost_cny=-3.0),
            }
        ),
        plan_id="P1",
        reconstruction=reconstruction,
    )

    assert plan.gross_profit_cny == pytest.approx(-50.0)
    assert plan.working_capital_cost_cny == pytest.approx(-3.0)
    assert METRIC_GROSS_PROFIT not in plan.caliber_gaps
    assert METRIC_WORKING_CAPITAL not in plan.caliber_gaps


def test_p01_cost_column_gap_registers_gross_profit_caliber() -> None:
    """全路径明细成本列残缺 → 登记毛利口径残缺（不再静默跳过）。"""
    reconstruction = PathReconstruction(
        path_detail=pd.DataFrame(
            [{"path_id": 1, "profit_cny": 100.0, "transport_cost_cny": None}]
        ),
        gross_margin=pd.DataFrame(),
        product_profitability=pd.DataFrame(),
        destination_profitability=pd.DataFrame(),
        notes=(),
    )

    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame()}), plan_id="P1", reconstruction=reconstruction
    )

    assert "transport_cost_cny" in plan.caliber_gaps[METRIC_GROSS_PROFIT]
    assert plan.cost_structure == {}


# ---------------------------------------------------------------------------
# P0-2：无毛利口径时瀑布可加合计返回 None（绝不显示 ¥0）
# ---------------------------------------------------------------------------


def test_p02_waterfall_total_is_none_without_additive_segments() -> None:
    target = AopTarget(working_capital_cny=500.0, otif_ratio=0.95)
    plan = _plan(working_capital_cny=450.0, otif_p10=0.96)

    card = evaluate_financial_gap(target, [plan]).cards[0]

    assert [segment.additive for segment in card.waterfall] == [False, False]
    assert card.waterfall_total_cny is None
    assert card.as_dict()["waterfall_total_cny"] is None


def test_p02_waterfall_total_none_when_gross_profit_caliber_missing() -> None:
    target = AopTarget(gross_profit_cny=200.0)
    plan = _plan(gross_profit_cny=None)

    card = evaluate_financial_gap(target, [plan]).cards[0]

    assert [segment.additive for segment in card.waterfall] == []
    assert card.waterfall_total_cny is None
    assert card.gap_publishable is False


def test_p02_real_zero_gap_still_returns_zero() -> None:
    """真实毛利缺口恰为 0.0 → 仍返回数值 0.0（与「无口径 None」严格区分）。"""
    target = AopTarget(gross_profit_cny=200.0)
    plan = _plan(gross_profit_cny=200.0)

    card = evaluate_financial_gap(target, [plan]).cards[0]

    assert card.waterfall_total_cny is not None
    assert card.waterfall_total_cny == pytest.approx(0.0)


def test_p02_brief_json_html_and_xlsx_never_show_zero_for_missing_caliber(tmp_path: Path) -> None:
    missing = _brief(
        AopTarget(working_capital_cny=500.0, otif_ratio=0.95),
        [_plan("P1", working_capital_cny=450.0, otif_p10=0.96)],
    )
    card = missing.plan_cards[0]
    assert card["waterfall_total_cny"] is None
    assert card["waterfall_total_text"] == "缺少毛利口径，无法计算"
    assert json.dumps(missing.as_dict(), ensure_ascii=False, default=str)

    html_text = render_executive_brief_html(missing)
    assert "缺少毛利口径，无法计算" in html_text

    out = write_executive_brief_xlsx(missing, tmp_path / "missing.xlsx")
    wf_rows = [
        [cell.value for cell in row]
        for row in load_workbook(out)["缺口瀑布"].iter_rows(min_row=2)
    ]
    total_rows = [row for row in wf_rows if row[1] == "可加段合计（毛利缺口）"]
    assert total_rows and total_rows[0][2] == "缺少毛利口径，无法计算"


def test_p02_brief_shows_zero_for_real_zero_gap(tmp_path: Path) -> None:
    real_zero = _brief(
        AopTarget(gross_profit_cny=200.0),
        [_plan("P1", gross_profit_cny=200.0, revenue_cny=1000.0)],
    )
    card = real_zero.plan_cards[0]
    assert card["waterfall_total_cny"] == pytest.approx(0.0)
    assert card["waterfall_total_text"] == "¥0"

    out = write_executive_brief_xlsx(real_zero, tmp_path / "zero.xlsx")
    wf_rows = [
        [cell.value for cell in row]
        for row in load_workbook(out)["缺口瀑布"].iter_rows(min_row=2)
    ]
    total_rows = [row for row in wf_rows if row[1] == "可加段合计（毛利缺口）"]
    assert total_rows and total_rows[0][2] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# P1-1：已设目标存在缺口径时禁止宣称「达标」与「维持方案」
# ---------------------------------------------------------------------------


def _four_metric_target() -> AopTarget:
    return AopTarget(
        revenue_cny=1000.0,
        gross_profit_cny=200.0,
        working_capital_cny=500.0,
        otif_ratio=0.95,
    )


def test_p11_one_of_four_judged_is_incomplete_never_on_track() -> None:
    """1/4 达标 + 3/4 缺实际值 → INCOMPLETE（绝不报 ON_TRACK），且不得输出「维持方案」。"""
    plan = _plan(revenue_cny=1100.0)  # 仅收入可判定，其余三项已设目标但缺实际值

    card = evaluate_financial_gap(_four_metric_target(), [plan]).cards[0]

    assert card.judged_target_count == 1
    assert card.total_target_count == 4
    assert card.business_status == STATUS_INCOMPLETE
    assert card.business_status != STATUS_ON_TRACK
    assert _metric(card.metrics, METRIC_REVENUE).judge_state == JUDGE_JUDGED
    assert _metric(card.metrics, METRIC_GROSS_PROFIT).judge_state == JUDGE_DATA_MISSING
    assert _metric(card.metrics, METRIC_WORKING_CAPITAL).judge_state == JUDGE_DATA_MISSING
    assert _metric(card.metrics, METRIC_OTIF).judge_state == JUDGE_DATA_MISSING
    assert card.actions[0].startswith("待补齐口径")
    assert not any("维持当前方案" in action for action in card.actions)
    assert not any("已设目标的各项口径均达标" in action for action in card.actions)


def test_p11_known_risk_is_never_masked_by_unjudged_targets() -> None:
    """已有未达标项时保留最差风险状态（不因口径不全而掩盖已知风险）。"""
    plan = _plan(revenue_cny=500.0)  # 收入缺口 50% → GAP_EXCEEDED

    card = evaluate_financial_gap(_four_metric_target(), [plan]).cards[0]

    assert card.business_status == STATUS_GAP_EXCEEDED
    assert card.actions[0].startswith("待补齐口径")


def test_p11_caliber_gap_on_targeted_metric_is_unjudged() -> None:
    """已设目标且命中 caliber_gaps → 不得计入「已判定」，即使 actual 有值。"""
    plan = _plan(
        revenue_cny=1100.0,
        gross_profit_cny=220.0,
        working_capital_cny=450.0,
        otif_p10=0.97,
        caliber_gaps={METRIC_OTIF: "交付口径残缺：未提供 DES 压测结果"},
    )

    card = evaluate_financial_gap(_four_metric_target(), [plan]).cards[0]

    assert _metric(card.metrics, METRIC_OTIF).judge_state == JUDGE_CALIBER_GAP
    assert card.judged_target_count == 3
    assert card.total_target_count == 4
    assert card.business_status == STATUS_INCOMPLETE
    assert card.gap_publishable is False
    assert card.actions[0].startswith("待补齐口径")


def test_p11_untargeted_metric_stays_not_targeted() -> None:
    """未设目标 ≠ 已设目标但缺实际值：前者不参与判定进度。"""
    card = evaluate_financial_gap(
        AopTarget(revenue_cny=1000.0), [_plan(revenue_cny=1100.0)]
    ).cards[0]

    assert _metric(card.metrics, METRIC_GROSS_PROFIT).judge_state == JUDGE_NOT_TARGETED
    assert card.judged_target_count == 1
    assert card.total_target_count == 1
    assert card.business_status == STATUS_ON_TRACK


def test_p11_zero_judged_targets_stays_unknown() -> None:
    """有已设目标但零已判定项 → UNKNOWN（不宣称达标，也不谎报口径不全的进度）。"""
    card = evaluate_financial_gap(
        AopTarget(otif_ratio=0.95), [_plan(revenue_cny=100.0)]
    ).cards[0]

    assert card.business_status == STATUS_UNKNOWN
    assert card.judged_target_count == 0
    assert card.total_target_count == 1


def test_p11_brief_reports_judge_progress_and_incomplete_status() -> None:
    brief = _brief(_four_metric_target(), [_plan("P1", revenue_cny=1100.0)])
    card = brief.plan_cards[0]

    assert card["business_status"] == STATUS_INCOMPLETE
    assert card["business_status_text"] == "口径不全，待补证"
    assert card["judged_target_count"] == 1
    assert card["total_target_count"] == 4
    assert card["judge_progress_text"] == "1/4 项已判定，3 项待补口径"
    assert not any("维持当前方案" in action for action in card["actions"])
    assert not any("已设目标的各项口径均达标" in action for action in card["actions"])

    html_text = render_executive_brief_html(brief)
    assert "口径不全，待补证" in html_text
    assert "1/4 项已判定，3 项待补口径" in html_text
    assert "维持当前方案" not in html_text


# ---------------------------------------------------------------------------
# P1-2：零 WACC 备用估值支持 period_days 时间加权平均
# ---------------------------------------------------------------------------


def test_p12_inventory_occupancy_is_time_weighted_by_period_days() -> None:
    """10 天 / 货值 100 与 30 天 / 货值 300 → 占用额必须是 250.0（而非等权 200.0）。"""
    frame = pd.DataFrame(
        [
            {"site_id": "DC1", "sku_id": "S1", "period": "M1", "ending_qty": 10.0, "period_days": 10},
            {"site_id": "DC1", "sku_id": "S1", "period": "M2", "ending_qty": 30.0, "period_days": 30},
        ]
    )

    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "inventory": frame}),
        plan_id="P1",
        unit_values={"S1": 10.0},
    )

    assert plan.working_capital_cny == pytest.approx(250.0)
    assert plan.working_capital_cny != pytest.approx(200.0)
    assert METRIC_WORKING_CAPITAL not in plan.caliber_gaps


def test_p12_inventory_conflicting_period_days_fails_closed() -> None:
    """同一期间多行天数不一致 → fail-closed 报口径残缺（绝不猜天数）。"""
    frame = pd.DataFrame(
        [
            {"site_id": "DC1", "sku_id": "S1", "period": "M1", "ending_qty": 10.0, "period_days": 10},
            {"site_id": "DC2", "sku_id": "S1", "period": "M1", "ending_qty": 5.0, "period_days": 30},
        ]
    )

    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "inventory": frame}),
        plan_id="P1",
        unit_values={"S1": 10.0},
    )

    assert plan.working_capital_cny is None
    assert "同一期间的 period_days 不一致" in plan.caliber_gaps[METRIC_WORKING_CAPITAL]


def test_p12_inventory_non_positive_or_missing_period_days_fails_closed() -> None:
    non_positive = pd.DataFrame(
        [{"site_id": "DC1", "sku_id": "S1", "period": "M1", "ending_qty": 10.0, "period_days": 0}]
    )
    plan_zero = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "inventory": non_positive}),
        plan_id="P1",
        unit_values={"S1": 10.0},
    )
    assert plan_zero.working_capital_cny is None
    assert "period_days" in plan_zero.caliber_gaps[METRIC_WORKING_CAPITAL]

    missing = pd.DataFrame(
        [{"site_id": "DC1", "sku_id": "S1", "period": "M1", "ending_qty": 10.0, "period_days": None}]
    )
    plan_missing = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "inventory": missing}),
        plan_id="P1",
        unit_values={"S1": 10.0},
    )
    assert plan_missing.working_capital_cny is None
    assert "period_days" in plan_missing.caliber_gaps[METRIC_WORKING_CAPITAL]


def test_p12_inventory_without_period_days_column_discloses_equal_weight() -> None:
    """确无 period_days 列时才按期间数等权平均，并在 notes 显式披露。"""
    frame = pd.DataFrame(
        [
            {"site_id": "DC1", "sku_id": "S1", "period": "M1", "ending_qty": 10.0},
            {"site_id": "DC1", "sku_id": "S1", "period": "M2", "ending_qty": 30.0},
        ]
    )

    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "inventory": frame}),
        plan_id="P1",
        unit_values={"S1": 10.0},
    )

    assert plan.working_capital_cny == pytest.approx(200.0)
    assert any("等权平均" in note for note in plan.notes)


def test_p12_working_capital_table_shares_same_weighting_and_fail_closed() -> None:
    """working_capital 表与 inventory 复用同一按期汇总与时间加权函数。"""
    frame = pd.DataFrame(
        [
            {
                "site_id": "DC1",
                "sku_id": "S1",
                "period": "M1",
                "ending_qty": 10.0,
                "unit_value_cny": 10.0,
                "period_days": 10,
                "working_capital_cost_cny": 1.0,
            },
            {
                "site_id": "DC1",
                "sku_id": "S1",
                "period": "M2",
                "ending_qty": 30.0,
                "unit_value_cny": 10.0,
                "period_days": 30,
                "working_capital_cost_cny": 2.0,
            },
        ]
    )

    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "working_capital": frame}), plan_id="P1"
    )

    assert plan.working_capital_cny == pytest.approx(250.0)
    assert plan.working_capital_cost_cny == pytest.approx(3.0)

    conflict = pd.DataFrame(
        [
            {
                "site_id": "DC1",
                "sku_id": "S1",
                "period": "M1",
                "ending_qty": 10.0,
                "unit_value_cny": 10.0,
                "period_days": 10,
                "working_capital_cost_cny": 1.0,
            },
            {
                "site_id": "DC2",
                "sku_id": "S1",
                "period": "M1",
                "ending_qty": 10.0,
                "unit_value_cny": 10.0,
                "period_days": 30,
                "working_capital_cost_cny": 1.0,
            },
        ]
    )
    plan_conflict = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "working_capital": conflict}), plan_id="P1"
    )
    assert plan_conflict.working_capital_cny is None
    assert "同一期间的 period_days 不一致" in plan_conflict.caliber_gaps[METRIC_WORKING_CAPITAL]
