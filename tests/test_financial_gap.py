"""Phase 4 切片 4.1-1 单测：AOP 财务缺口与多方案权衡（engine/no/postprocess/financial_gap.py）。

覆盖：方向感知的状态判定与阈值、毛利缺口瀑布恒等式与非可加项、口径残缺只阻断
``gap_publishable``（绝不改写 ``kpi_publishable``）、1..N 方案与基线对比、
NO 结果 / DES 摘要适配的只读性、参数校验与 JSON 可序列化。

本文件不依赖任何案例包（零案例硬编码）。
"""

from __future__ import annotations

import json

import pandas as pd
import pytest

from engine.no.contracts import NoPlanResult, NoRunConfig
from engine.no.modules.tariffs_and_finance import REVENUE_LABEL
from engine.no.postprocess.financial_gap import (
    METRIC_GROSS_PROFIT,
    METRIC_OTIF,
    METRIC_REVENUE,
    METRIC_WORKING_CAPITAL,
    STATUS_AT_RISK,
    STATUS_GAP_EXCEEDED,
    STATUS_ON_TRACK,
    STATUS_UNKNOWN,
    AopTarget,
    PlanFinancials,
    evaluate_financial_gap,
    plan_financials_from_no_result,
)
from engine.no.postprocess.path_reconstructor import PathReconstruction


def _target(**kwargs: float) -> AopTarget:
    return AopTarget(**kwargs)


def _plan(plan_id: str = "P1", **kwargs: object) -> PlanFinancials:
    return PlanFinancials(plan_id=plan_id, **kwargs)  # type: ignore[arg-type]


def _metric(card_metrics: tuple, metric: str):
    return next(item for item in card_metrics if item.metric == metric)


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


# ---------------------------------------------------------------------------
# 状态判定
# ---------------------------------------------------------------------------


def test_all_targets_met_is_on_track() -> None:
    target = _target(revenue_cny=1000.0, gross_profit_cny=200.0, working_capital_cny=500.0, otif_ratio=0.95)
    plan = _plan(
        revenue_cny=1100.0,
        gross_profit_cny=220.0,
        working_capital_cny=450.0,
        otif_p10=0.96,
    )

    report = evaluate_financial_gap(target, [plan])
    card = report.cards[0]

    assert card.business_status == STATUS_ON_TRACK
    assert all(item.status == STATUS_ON_TRACK for item in card.metrics)
    assert card.gap_publishable is True
    assert card.gap_gate_reason == ""
    assert card.actions == ("已设目标的各项口径均达标，维持当前方案并留痕",)


def test_thresholds_and_direction_are_metric_aware() -> None:
    target = _target(revenue_cny=1000.0, gross_profit_cny=200.0, working_capital_cny=500.0)
    plan = _plan(
        revenue_cny=970.0,  # 缺口 3% → AT_RISK
        gross_profit_cny=180.0,  # 缺口 10% → GAP_EXCEEDED
        working_capital_cny=560.0,  # 占用超上限 12% → GAP_EXCEEDED（越低越好）
    )

    card = evaluate_financial_gap(target, [plan]).cards[0]

    assert _metric(card.metrics, METRIC_REVENUE).status == STATUS_AT_RISK
    assert _metric(card.metrics, METRIC_GROSS_PROFIT).status == STATUS_GAP_EXCEEDED
    working_capital = _metric(card.metrics, METRIC_WORKING_CAPITAL)
    assert working_capital.status == STATUS_GAP_EXCEEDED
    assert working_capital.shortfall == pytest.approx(60.0)
    assert card.business_status == STATUS_GAP_EXCEEDED
    assert any("库存资金占用超出目标" in action for action in card.actions)


def test_working_capital_below_cap_is_on_track() -> None:
    target = _target(working_capital_cny=500.0)
    card = evaluate_financial_gap(target, [_plan(working_capital_cny=480.0)]).cards[0]

    gap = _metric(card.metrics, METRIC_WORKING_CAPITAL)
    assert gap.status == STATUS_ON_TRACK
    assert gap.shortfall == pytest.approx(-20.0)


def test_zero_target_uses_absolute_rule() -> None:
    """目标为 0 时不计算比例，按绝对缺口判定并区分方向。"""
    target = _target(revenue_cny=0.0, working_capital_cny=0.0)
    card = evaluate_financial_gap(target, [_plan(revenue_cny=10.0, working_capital_cny=10.0)]).cards[0]

    revenue = _metric(card.metrics, METRIC_REVENUE)
    working_capital = _metric(card.metrics, METRIC_WORKING_CAPITAL)

    assert revenue.shortfall_ratio is None
    assert revenue.status == STATUS_ON_TRACK  # 越高越好：超额达成
    assert working_capital.shortfall == pytest.approx(10.0)
    assert working_capital.status == STATUS_GAP_EXCEEDED  # 越低越好：超出上限 0


def test_untargeted_metrics_are_unknown_and_not_judged() -> None:
    card = evaluate_financial_gap(_target(revenue_cny=100.0), [_plan(revenue_cny=100.0)]).cards[0]

    assert _metric(card.metrics, METRIC_REVENUE).status == STATUS_ON_TRACK
    assert _metric(card.metrics, METRIC_GROSS_PROFIT).status == STATUS_UNKNOWN
    assert _metric(card.metrics, METRIC_OTIF).status == STATUS_UNKNOWN
    assert card.business_status == STATUS_ON_TRACK


def test_no_judged_metric_yields_unknown_business_status() -> None:
    card = evaluate_financial_gap(_target(), [_plan(revenue_cny=100.0)]).cards[0]

    assert card.business_status == STATUS_UNKNOWN
    assert card.gap_publishable is True


# ---------------------------------------------------------------------------
# 瀑布
# ---------------------------------------------------------------------------


def test_waterfall_additive_identity_and_non_additive_items() -> None:
    target = _target(revenue_cny=1000.0, gross_profit_cny=250.0, working_capital_cny=500.0, otif_ratio=0.95)
    plan = _plan(
        revenue_cny=900.0,
        gross_profit_cny=180.0,
        working_capital_cny=540.0,
        otif_p10=0.90,
    )

    card = evaluate_financial_gap(target, [plan]).cards[0]
    additive = [item for item in card.waterfall if item.additive]
    non_additive = [item for item in card.waterfall if not item.additive]

    gross_profit_gap = 250.0 - 180.0
    assert card.waterfall_total_cny == pytest.approx(gross_profit_gap)
    assert sum(item.amount for item in additive) == pytest.approx(gross_profit_gap)
    assert [item.key for item in additive] == ["revenue_effect", "margin_effect"]
    assert {item.key for item in non_additive} == {"working_capital_delta", "otif_p10_gap"}
    assert all(item.unit in {"CNY", "RATIO"} for item in card.waterfall)
    assert _metric(card.metrics, METRIC_GROSS_PROFIT).shortfall == pytest.approx(gross_profit_gap)


def test_waterfall_not_decomposed_without_revenue_target() -> None:
    target = _target(gross_profit_cny=250.0)
    card = evaluate_financial_gap(target, [_plan(gross_profit_cny=180.0, revenue_cny=900.0)]).cards[0]

    assert [item.key for item in card.waterfall] == ["gross_profit_gap"]
    assert card.waterfall[0].amount == pytest.approx(70.0)
    assert "不做收入效应与毛利率效应分解" in card.waterfall[0].note


def test_waterfall_not_decomposed_when_target_revenue_is_zero() -> None:
    """目标收入为 0 时不分解；可加合计仍等于毛利缺口。"""
    target = _target(revenue_cny=0.0, gross_profit_cny=100.0)
    card = evaluate_financial_gap(target, [_plan(revenue_cny=0.0, gross_profit_cny=40.0)]).cards[0]

    assert [item.key for item in card.waterfall] == ["gross_profit_gap"]
    assert card.waterfall_total_cny == pytest.approx(60.0)


# ---------------------------------------------------------------------------
# 门禁分离：经营缺口 vs 口径残缺
# ---------------------------------------------------------------------------


def test_business_gap_never_blocks_kpi_publishable() -> None:
    target = _target(gross_profit_cny=1000.0)
    plan = _plan(gross_profit_cny=100.0, kpi_publishable=True, kpi_gate_reason="")

    card = evaluate_financial_gap(target, [plan]).cards[0]

    assert card.business_status == STATUS_GAP_EXCEEDED
    assert card.gap_publishable is True
    assert card.kpi_publishable is True
    assert card.kpi_gate_reason == ""


def test_caliber_gap_blocks_gap_publishable_with_chinese_reason() -> None:
    target = _target(revenue_cny=1000.0, gross_profit_cny=200.0)
    plan = _plan(
        caliber_gaps={
            METRIC_REVENUE: "财务口径残缺：IR 未登记收入单价，收入与毛利按 0 归因",
            METRIC_GROSS_PROFIT: "财务口径残缺：IR 未登记收入单价，收入与毛利按 0 归因",
        },
        kpi_publishable=True,
    )

    card = evaluate_financial_gap(target, [plan]).cards[0]

    assert card.gap_publishable is False
    assert "财务口径残缺" in card.gap_gate_reason
    assert card.kpi_publishable is True  # 既有门禁结论不被改写


def test_missing_actual_for_targeted_metric_blocks_publish() -> None:
    target = _target(otif_ratio=0.95)
    card = evaluate_financial_gap(target, [_plan(revenue_cny=100.0)]).cards[0]

    assert card.gap_publishable is False
    assert "OTIF" in card.gap_gate_reason
    assert card.business_status == STATUS_UNKNOWN


def test_untargeted_caliber_gap_does_not_block() -> None:
    target = _target(revenue_cny=1000.0)
    plan = _plan(
        revenue_cny=1000.0,
        caliber_gaps={METRIC_WORKING_CAPITAL: "营运资金口径残缺：结果包缺少 working_capital 明细"},
    )

    card = evaluate_financial_gap(target, [plan]).cards[0]

    assert card.gap_publishable is True
    assert card.gap_gate_reason == ""


# ---------------------------------------------------------------------------
# 多方案与基线
# ---------------------------------------------------------------------------


def test_multiple_plans_with_baseline_deltas() -> None:
    target = _target(gross_profit_cny=300.0, working_capital_cny=500.0)
    plans = [
        _plan("P1", label="基准", gross_profit_cny=200.0, working_capital_cny=520.0, otif_p10=0.90),
        _plan("P2", label="利润优先", gross_profit_cny=280.0, working_capital_cny=560.0, otif_p10=0.88),
        _plan("P3", label="现金流优先", gross_profit_cny=240.0, working_capital_cny=430.0, otif_p10=0.92),
    ]

    report = evaluate_financial_gap(target, plans, baseline_plan_id="P1")

    assert [card.plan_id for card in report.cards] == ["P1", "P2", "P3"]
    assert report.cards[0].profit_delta_vs_baseline_cny == pytest.approx(0.0)
    assert report.cards[1].profit_delta_vs_baseline_cny == pytest.approx(80.0)
    assert report.cards[2].working_capital_delta_vs_baseline_cny == pytest.approx(-90.0)
    assert report.cards[2].otif_p10_delta_vs_baseline == pytest.approx(0.02)
    assert report.baseline_plan_id == "P1"


def test_no_baseline_leaves_deltas_none() -> None:
    report = evaluate_financial_gap(_target(gross_profit_cny=100.0), [_plan(gross_profit_cny=90.0)])

    assert report.baseline_plan_id is None
    assert report.cards[0].profit_delta_vs_baseline_cny is None


def test_parameter_validation() -> None:
    target = _target(gross_profit_cny=100.0)
    plan = _plan(gross_profit_cny=90.0)

    with pytest.raises(ValueError, match="至少需要 1 套已解方案"):
        evaluate_financial_gap(target, [])
    with pytest.raises(ValueError, match="plan_id 必须唯一"):
        evaluate_financial_gap(target, [plan, _plan("P1", gross_profit_cny=80.0)])
    with pytest.raises(ValueError, match="baseline_plan_id"):
        evaluate_financial_gap(target, [plan], baseline_plan_id="NOPE")
    with pytest.raises(ValueError, match="不能为负"):
        evaluate_financial_gap(target, [plan], on_track_tolerance=-0.1)
    with pytest.raises(ValueError, match="不得小于"):
        evaluate_financial_gap(target, [plan], on_track_tolerance=0.1, at_risk_tolerance=0.05)
    with pytest.raises(ValueError, match="必须是非负有限数"):
        _target(revenue_cny=-1.0)
    with pytest.raises(ValueError, match="必须在 0 与 1 之间"):
        _target(otif_ratio=1.5)
    with pytest.raises(ValueError, match="plan_id 不能为空"):
        PlanFinancials(plan_id="  ")


def test_assumption_set_confirmed_flag_is_explicit() -> None:
    target = _target(gross_profit_cny=100.0)
    plans = [_plan(gross_profit_cny=90.0)]

    sandbox = evaluate_financial_gap(target, plans)
    confirmed = evaluate_financial_gap(target, plans, assumption_set_confirmed=True)

    assert sandbox.assumption_set_confirmed is False
    assert any("assumption_set_confirmed=false" in note for note in sandbox.notes)
    assert confirmed.assumption_set_confirmed is True
    assert not any("assumption_set_confirmed=false" in note for note in confirmed.notes)


def test_report_is_json_serializable() -> None:
    target = _target(revenue_cny=1000.0, gross_profit_cny=200.0, otif_ratio=0.95)
    plan = _plan(revenue_cny=950.0, gross_profit_cny=180.0, otif_p10=0.93, cost_structure={"transport_cost_cny": 12.0})

    payload = json.loads(json.dumps(evaluate_financial_gap(target, [plan]).as_dict(), ensure_ascii=False))

    assert payload["cards"][0]["plan_id"] == "P1"
    assert payload["target"][METRIC_REVENUE] == 1000.0
    assert payload["cards"][0]["business_status"] == STATUS_GAP_EXCEEDED


# ---------------------------------------------------------------------------
# NO 结果 / DES 摘要适配（只读）
# ---------------------------------------------------------------------------


def _revenue_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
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
        ]
    )


def _working_capital_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "site_id": "DC1",
                "sku_id": "S1",
                "period": "M1",
                "ending_qty": 10.0,
                "unit_value_cny": 60.0,
                "wacc_annual_rate": 0.08,
                "period_days": 30,
                "working_capital_cost_cny": 3.95,
            }
        ]
    )


def test_adapter_reads_tables_and_des_bands_without_mutation() -> None:
    tables = {"revenue": _revenue_frame(), "working_capital": _working_capital_frame()}
    result = _result(tables)
    reconstruction = PathReconstruction(
        path_detail=pd.DataFrame(
            [
                {
                    "path_id": 1,
                    "transport_cost_cny": 30.0,
                    "purchase_cost_cny": 600.0,
                    "revenue_cny": 1000.0,
                    "profit_cny": 370.0,
                }
            ]
        ),
        gross_margin=pd.DataFrame(),
        product_profitability=pd.DataFrame(),
        destination_profitability=pd.DataFrame(),
        notes=(),
    )
    des_summary = {
        "otif_band": {"mean": 0.94, "p10": 0.90, "p50": 0.95, "p90": 0.98},
        "ttr_band": {"p90_days": 12.0},
    }

    plan = plan_financials_from_no_result(
        result,
        plan_id="P1",
        label="基准",
        reconstruction=reconstruction,
        des_summary=des_summary,
    )

    assert plan.revenue_cny == pytest.approx(1000.0)
    # cost_breakdown 为空 → 取全路径还原 path_detail.profit_cny 合计（不取标准单位价差 400）
    assert plan.gross_profit_cny == pytest.approx(370.0)
    assert plan.working_capital_cny == pytest.approx(600.0)
    assert plan.working_capital_cost_cny == pytest.approx(3.95)
    assert plan.otif_p10 == pytest.approx(0.90)
    assert plan.otif_p90 == pytest.approx(0.98)
    assert plan.ttr_p90_days == pytest.approx(12.0)
    assert plan.cost_structure["transport_cost_cny"] == pytest.approx(30.0)
    assert plan.caliber_gaps == {}
    assert plan.kpi_publishable is True

    # 只读：结果对象与输入表均未被改写
    assert result.kpi_publishable is True
    assert result.kpi_gate_reason == ""
    assert result.tables["revenue"].equals(_revenue_frame())
    assert result.tables["working_capital"].equals(_working_capital_frame())


def test_adapter_flags_missing_calibers_without_zero_substitution() -> None:
    result = _result({"flows": pd.DataFrame([{"lane_id": "L1", "sku_id": "S1", "period": "M1", "qty": 1.0}])})

    plan = plan_financials_from_no_result(result, plan_id="P1")

    assert plan.revenue_cny is None
    assert plan.gross_profit_cny is None
    assert plan.working_capital_cny is None
    assert plan.otif_p10 is None
    assert set(plan.caliber_gaps) == {
        METRIC_REVENUE,
        METRIC_GROSS_PROFIT,
        METRIC_WORKING_CAPITAL,
        METRIC_OTIF,
    }
    assert "财务口径残缺" in plan.caliber_gaps[METRIC_REVENUE]
    assert "营运资金口径残缺" in plan.caliber_gaps[METRIC_WORKING_CAPITAL]
    assert "交付口径残缺" in plan.caliber_gaps[METRIC_OTIF]


def test_adapter_flags_empty_revenue_table_and_reconstruction_note() -> None:
    result = _result({"revenue": _revenue_frame().iloc[0:0], "working_capital": _working_capital_frame()})
    reconstruction = PathReconstruction(
        path_detail=pd.DataFrame(),
        gross_margin=pd.DataFrame(),
        product_profitability=pd.DataFrame(),
        destination_profitability=pd.DataFrame(),
        notes=("IR 未登记收入单价：收入与毛利按 0 归因",),
    )

    plan = plan_financials_from_no_result(result, plan_id="P1", reconstruction=reconstruction)

    assert plan.revenue_cny is None
    assert "IR 未登记收入单价" in plan.caliber_gaps[METRIC_REVENUE]
    assert "IR 未登记收入单价：收入与毛利按 0 归因" in plan.notes
    assert plan.working_capital_cny == pytest.approx(600.0)


def test_adapter_caliber_gap_only_blocks_targeted_metrics() -> None:
    result = _result({"revenue": _revenue_frame()})
    plan = plan_financials_from_no_result(result, plan_id="P1")

    report = evaluate_financial_gap(_target(revenue_cny=1000.0), [plan])

    assert report.cards[0].gap_publishable is True
    assert report.cards[0].business_status == STATUS_ON_TRACK


# ---------------------------------------------------------------------------
# 复审修复 ①：多期库存资金占用是存量（按期间汇总 + period_days 时间加权）
# ---------------------------------------------------------------------------


def _wc_frame(rows: list[dict[str, object]], *, with_days: bool = True) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    if not with_days:
        frame = frame.drop(columns=["period_days"])
    return frame


def test_multi_period_occupancy_is_stock_not_flow() -> None:
    """3 期持平库存：占用额 = 单期值（不是 3 倍），营运资金成本 = 3 期合计。"""
    frame = _wc_frame(
        [
            {
                "site_id": "DC1",
                "sku_id": "S1",
                "period": period,
                "ending_qty": 10.0,
                "unit_value_cny": 60.0,
                "wacc_annual_rate": 0.08,
                "period_days": 30,
                "working_capital_cost_cny": 3.95,
            }
            for period in ("M1", "M2", "M3")
        ]
    )

    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "working_capital": frame}), plan_id="P1"
    )

    assert plan.working_capital_cny == pytest.approx(600.0)
    assert plan.working_capital_cny != pytest.approx(1800.0)
    assert plan.working_capital_cost_cny == pytest.approx(3 * 3.95)


def test_occupancy_is_time_weighted_by_period_days() -> None:
    """不等长期间：加权平均 (600×30 + 1200×60) / 90 = 1000，而非期间均值 900。"""
    frame = _wc_frame(
        [
            {
                "site_id": "DC1",
                "sku_id": "S1",
                "period": "M1",
                "ending_qty": 10.0,
                "unit_value_cny": 60.0,
                "period_days": 30,
                "working_capital_cost_cny": 1.0,
            },
            {
                "site_id": "DC1",
                "sku_id": "S1",
                "period": "M2",
                "ending_qty": 20.0,
                "unit_value_cny": 60.0,
                "period_days": 60,
                "working_capital_cost_cny": 2.0,
            },
        ]
    )

    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "working_capital": frame}), plan_id="P1"
    )

    assert plan.working_capital_cny == pytest.approx(1000.0)
    assert plan.working_capital_cny != pytest.approx(900.0)
    assert plan.working_capital_cost_cny == pytest.approx(3.0)


def test_occupancy_falls_back_to_period_mean_without_period_days() -> None:
    frame = _wc_frame(
        [
            {
                "site_id": "DC1",
                "sku_id": "S1",
                "period": period,
                "ending_qty": qty,
                "unit_value_cny": 60.0,
                "period_days": 30,
                "working_capital_cost_cny": 1.0,
            }
            for period, qty in (("M1", 10.0), ("M2", 20.0), ("M3", 30.0))
        ],
        with_days=False,
    )

    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "working_capital": frame}), plan_id="P1"
    )

    # 每期占用 600 / 1200 / 1800 → 缺 period_days 时按期间数求均值
    assert plan.working_capital_cny == pytest.approx(1200.0)


def _inventory_frame() -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for period in ("M1", "M2"):
        for sku_id, ending in (("S1", 10.0), ("S2", 5.0)):
            rows.append(
                {
                    "site_id": "DC1",
                    "sku_id": sku_id,
                    "period": period,
                    "beginning_qty": 0.0,
                    "ending_qty": ending,
                    "holding_cost_cny_per_unit": 1.0,
                    "holding_cost_cny": ending,
                }
            )
    return pd.DataFrame(rows)


def test_inventory_unit_values_fallback_when_wacc_zero() -> None:
    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "inventory": _inventory_frame()}),
        plan_id="P1",
        unit_values={"S1": 60.0, "S2": 100.0},
    )

    # 每期 10×60 + 5×100 = 1100；两期等长 → 1100
    assert plan.working_capital_cny == pytest.approx(1100.0)
    assert plan.working_capital_cost_cny is None
    assert METRIC_WORKING_CAPITAL not in plan.caliber_gaps


def test_inventory_fallback_requires_full_unit_value_coverage() -> None:
    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "inventory": _inventory_frame()}),
        plan_id="P1",
        unit_values={"S1": 60.0},
    )

    assert plan.working_capital_cny is None
    assert "unit_values 未覆盖 SKU" in plan.caliber_gaps[METRIC_WORKING_CAPITAL]


def test_inventory_without_unit_values_keeps_caliber_gap() -> None:
    plan = plan_financials_from_no_result(
        _result({"revenue": _revenue_frame(), "inventory": _inventory_frame()}), plan_id="P1"
    )

    assert plan.working_capital_cny is None
    assert "营运资金口径残缺" in plan.caliber_gaps[METRIC_WORKING_CAPITAL]


# ---------------------------------------------------------------------------
# 复审修复 ②：毛利 = 收入 − 全部网络成本（剔除「收入」负项）
# ---------------------------------------------------------------------------


def _network_result(*, transport: float, tariff: float, objective_mode: str) -> NoPlanResult:
    breakdown: dict[str, float] = {"运输": transport, "关税": tariff}
    if objective_mode == "MAX_PROFIT":
        breakdown[REVENUE_LABEL] = -1000.0  # MAX_PROFIT：收入以负系数进入目标，必须剔除
    return _result(
        {"revenue": _revenue_frame()},
        cost_breakdown=breakdown,
        objective_mode=objective_mode,
    )


@pytest.mark.parametrize("objective_mode", ["MIN_COST", "MAX_PROFIT"])
def test_gross_profit_deducts_network_costs(objective_mode: str) -> None:
    baseline = plan_financials_from_no_result(
        _network_result(transport=100.0, tariff=50.0, objective_mode=objective_mode),
        plan_id="P1",
        label="基准",
    )
    alternative = plan_financials_from_no_result(
        _network_result(transport=300.0, tariff=80.0, objective_mode=objective_mode),
        plan_id="P2",
        label="高价网络",
    )

    assert baseline.revenue_cny == pytest.approx(1000.0)
    assert alternative.revenue_cny == pytest.approx(1000.0)
    # 1000 − 150 = 850；不取 revenue 表的标准单位价差 400
    assert baseline.gross_profit_cny == pytest.approx(850.0)
    assert alternative.gross_profit_cny == pytest.approx(620.0)
    assert any("毛利口径" in note for note in baseline.notes)

    report = evaluate_financial_gap(
        _target(gross_profit_cny=800.0), [baseline, alternative], baseline_plan_id="P1"
    )
    assert report.cards[0].profit_delta_vs_baseline_cny == pytest.approx(0.0)
    assert report.cards[1].profit_delta_vs_baseline_cny == pytest.approx(-230.0)


def test_gross_profit_caliber_gap_when_no_cost_source() -> None:
    """cost_breakdown 为空且无全路径还原 → 判毛利口径残缺，不退回标准价差。"""
    plan = plan_financials_from_no_result(_result({"revenue": _revenue_frame()}), plan_id="P1")

    assert plan.revenue_cny == pytest.approx(1000.0)
    assert plan.gross_profit_cny is None
    assert "毛利口径残缺" in plan.caliber_gaps[METRIC_GROSS_PROFIT]

    card = evaluate_financial_gap(_target(gross_profit_cny=400.0), [plan]).cards[0]
    assert card.gap_publishable is False


# ---------------------------------------------------------------------------
# 复审修复 ③：设了目标的指标命中 caliber_gaps 即阻断（即使 actual 有值）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("actual", [0.0, 500.0])
def test_caliber_gap_blocks_even_when_actual_present(actual: float) -> None:
    reason = "财务口径残缺：IR 未登记收入单价，收入与毛利按 0 归因"
    plan = _plan(revenue_cny=actual, caliber_gaps={METRIC_REVENUE: reason}, kpi_publishable=True)

    card = evaluate_financial_gap(_target(revenue_cny=1000.0), [plan]).cards[0]

    assert card.gap_publishable is False
    assert reason in card.gap_gate_reason
    assert card.kpi_publishable is True  # 既有门禁结论不被改写


def test_adapter_caliber_gap_blocks_even_with_non_empty_revenue() -> None:
    result = _result({"revenue": _revenue_frame()}, cost_breakdown={"运输": 100.0})
    reconstruction = PathReconstruction(
        path_detail=pd.DataFrame([{"path_id": 1, "profit_cny": 370.0, "revenue_cny": 1000.0}]),
        gross_margin=pd.DataFrame(),
        product_profitability=pd.DataFrame(),
        destination_profitability=pd.DataFrame(),
        notes=("IR 未登记收入单价：收入与毛利按 0 归因",),
    )

    plan = plan_financials_from_no_result(result, plan_id="P1", reconstruction=reconstruction)

    assert plan.revenue_cny == pytest.approx(1000.0)  # actual 非 None
    assert "IR 未登记收入单价" in plan.caliber_gaps[METRIC_REVENUE]

    card = evaluate_financial_gap(_target(revenue_cny=1000.0), [plan]).cards[0]
    assert card.gap_publishable is False
    assert "IR 未登记收入单价" in card.gap_gate_reason
    assert card.kpi_publishable is True
