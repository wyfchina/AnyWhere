"""AOP 财务缺口与多方案权衡（确定性后处理，纯函数，不进求解器）。

Phase 4 切片 4.1-1：**无状态纯计算**——零 DDL、不改 ``engine/no/kernel.py``、
不改 ``NoRunConfig`` / ``NoModelInput`` 字段结构与既有指纹；只读结果表，不改写任何输入对象。

口径约定
--------

* ``shortfall`` 统一为「未达标幅度」：**正数 = 未达标**，负数 = 超额达成。
  收入 / 毛利 / OTIF 越高越好（``shortfall = 目标 − 实际``）；
  库存资金占用越低越好（``shortfall = 实际 − 目标上限``）。
* 瀑布只对**毛利缺口**做可加分解（收入效应 + 毛利率效应，恒等式成立）；
  库存资金占用差额与 OTIF 差额标记 ``additive=False``，**不参与金额求和**。
* **经营缺口不是计算失效**：本模块绝不改写 ``NoPlanResult.kpi_publishable`` /
  ``kpi_gate_reason``；经营状态走独立字段 ``business_status``
  （``ON_TRACK`` / ``AT_RISK`` / ``GAP_EXCEEDED``）。
* **口径残缺**（收入单价缺失、营运资金明细缺失、设了 OTIF 目标但无 DES 结果、
  毛利无法核算全网经营利润）只输出独立字段 ``gap_publishable=False`` + 中文
  ``gap_gate_reason``；**只要某指标设了 AOP 目标**，命中 ``caliber_gaps`` 或缺实际值
  任一条件即阻断（即使实际值为 0 或部分正值）。
* **毛利口径**：``revenue_cny − cost_breakdown 全部成本科目合计``（显式剔除
  ``tariffs_and_finance.REVENUE_LABEL`` 负收入项，MIN_COST 与 MAX_PROFIT 均适用），
  **不退回** revenue 表的「售价 − 标准单位成本」标准价差（否则同交付量、异网络成本
  的方案利润差额恒为 0）；``cost_breakdown`` 为空且传入非空全路径还原时取
  ``path_detail["profit_cny"].sum()``；两者皆无则判毛利口径残缺。
* **库存资金占用是存量**：按 ``period`` 汇总每期全网库存货值后按 ``period_days``
  做**时间加权平均**（缺 ``period_days`` 时按期间数求均值）；
  ``working_capital_cost_cny`` 为流量，保持**全期合计**。
* **方案来源不写死**：调用方传入任意 1..N 套已解 NO 方案（可选附 DES 压测摘要）。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from engine.no.contracts import NoPlanResult
from engine.no.postprocess.path_reconstructor import PathReconstruction

_TOLERANCE = 1e-9
_RESIDUAL_TOLERANCE = 1e-6

METRIC_REVENUE = "revenue_cny"
METRIC_GROSS_PROFIT = "gross_profit_cny"
METRIC_WORKING_CAPITAL = "working_capital_cny"
METRIC_OTIF = "otif_ratio"

HIGHER_IS_BETTER = "HIGHER_IS_BETTER"
LOWER_IS_BETTER = "LOWER_IS_BETTER"

STATUS_ON_TRACK = "ON_TRACK"
STATUS_AT_RISK = "AT_RISK"
STATUS_GAP_EXCEEDED = "GAP_EXCEEDED"
STATUS_UNKNOWN = "UNKNOWN"

_STATUS_RANK: dict[str, int] = {
    STATUS_ON_TRACK: 0,
    STATUS_AT_RISK: 1,
    STATUS_GAP_EXCEEDED: 2,
}

_METRIC_DIRECTIONS: dict[str, str] = {
    METRIC_REVENUE: HIGHER_IS_BETTER,
    METRIC_GROSS_PROFIT: HIGHER_IS_BETTER,
    METRIC_WORKING_CAPITAL: LOWER_IS_BETTER,
    METRIC_OTIF: HIGHER_IS_BETTER,
}

_METRIC_LABELS: dict[str, str] = {
    METRIC_REVENUE: "收入",
    METRIC_GROSS_PROFIT: "毛利",
    METRIC_WORKING_CAPITAL: "库存资金占用",
    METRIC_OTIF: "OTIF",
}

#: 指标 → ``PlanFinancials`` 字段；OTIF 取 **DES P10**（交付风险下界）作为实际值
_METRIC_PLAN_ATTRS: dict[str, str] = {
    METRIC_REVENUE: "revenue_cny",
    METRIC_GROSS_PROFIT: "gross_profit_cny",
    METRIC_WORKING_CAPITAL: "working_capital_cny",
    METRIC_OTIF: "otif_p10",
}

#: 全路径明细中的成本列（用于权衡卡的成本结构，不参与缺口分解）
_COST_COLUMNS: tuple[str, ...] = (
    "transport_cost_cny",
    "tariff_cny",
    "customer_tariff_cny",
    "carrying_cost_cny",
    "production_cost_cny",
    "purchase_cost_cny",
    "other_cost_cny",
    "initial_cost_cny",
    "closing_cost_cny",
    "inbound_cost_cny",
    "outbound_cost_cny",
)


# ---------------------------------------------------------------------------
# 数据契约
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AopTarget:
    """AOP 目标（全部可选；``None`` 表示该项不设目标、不判定）。"""

    revenue_cny: float | None = None
    gross_profit_cny: float | None = None
    #: 期末库存资金占用**上限**（占用额口径，非营运资金成本）
    working_capital_cny: float | None = None
    otif_ratio: float | None = None

    def __post_init__(self) -> None:
        for name in ("revenue_cny", "gross_profit_cny", "working_capital_cny"):
            value = getattr(self, name)
            if value is None:
                continue
            if not math.isfinite(float(value)) or float(value) < 0:
                raise ValueError(f"AOP 目标 {name} 必须是非负有限数：{value}")
        if self.otif_ratio is not None and not 0.0 <= float(self.otif_ratio) <= 1.0:
            raise ValueError(f"AOP 目标 otif_ratio 必须在 0 与 1 之间：{self.otif_ratio}")

    def as_dict(self) -> dict[str, float | None]:
        return {
            METRIC_REVENUE: self.revenue_cny,
            METRIC_GROSS_PROFIT: self.gross_profit_cny,
            METRIC_WORKING_CAPITAL: self.working_capital_cny,
            METRIC_OTIF: self.otif_ratio,
        }


@dataclass(frozen=True)
class PlanFinancials:
    """单套已解方案的财务与交付口径（由调用方从 NO 结果 / DES 摘要构造）。

    ``caliber_gaps`` 以指标键（``METRIC_*``）映射中文口径残缺原因；
    只有**设了目标**的指标命中残缺才会阻断 ``gap_publishable``。
    """

    plan_id: str
    label: str = ""
    revenue_cny: float | None = None
    #: 真实全网经营利润 = 收入 − 全部网络成本（剔除「收入」负项），非标准单位价差
    gross_profit_cny: float | None = None
    #: 库存资金占用额（**存量**：按期间汇总期末货值后做时间加权平均）
    working_capital_cny: float | None = None
    #: 营运资金成本（占用额 × WACC × 期间天数口径），与占用额分列
    working_capital_cost_cny: float | None = None
    otif_p10: float | None = None
    otif_p50: float | None = None
    otif_p90: float | None = None
    ttr_p90_days: float | None = None
    cost_structure: Mapping[str, float] = field(default_factory=dict)
    caliber_gaps: Mapping[str, str] = field(default_factory=dict)
    kpi_publishable: bool | None = None
    kpi_gate_reason: str = ""
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not str(self.plan_id).strip():
            raise ValueError("plan_id 不能为空")
        for name in (
            "revenue_cny",
            "gross_profit_cny",
            "working_capital_cny",
            "working_capital_cost_cny",
            "otif_p10",
            "otif_p50",
            "otif_p90",
            "ttr_p90_days",
        ):
            value = getattr(self, name)
            if value is not None and not math.isfinite(float(value)):
                raise ValueError(f"方案 {self.plan_id} 的 {name} 必须是有限数：{value}")


@dataclass(frozen=True)
class MetricGap:
    """单项指标的 AOP 缺口。"""

    metric: str
    direction: str
    target: float | None
    actual: float | None
    #: 未达标幅度（正数 = 未达标）
    shortfall: float | None
    #: ``shortfall / |目标|``；目标为 0 时为 ``None``
    shortfall_ratio: float | None
    status: str
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "label": _METRIC_LABELS.get(self.metric, self.metric),
            "direction": self.direction,
            "target": self.target,
            "actual": self.actual,
            "shortfall": self.shortfall,
            "shortfall_ratio": self.shortfall_ratio,
            "status": self.status,
            "note": self.note,
        }


@dataclass(frozen=True)
class WaterfallSegment:
    """缺口瀑布的一段。``additive=False`` 的段不参与金额合计。"""

    key: str
    label: str
    unit: str
    amount: float
    additive: bool = True
    basis: str = ""
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "unit": self.unit,
            "amount": self.amount,
            "additive": self.additive,
            "basis": self.basis,
            "note": self.note,
        }


@dataclass(frozen=True)
class PlanTradeoffCard:
    """单套方案的权衡卡（并列利润 / 资金占用 / 交付风险下界 / 行动建议）。"""

    plan_id: str
    label: str
    business_status: str
    metrics: tuple[MetricGap, ...]
    waterfall: tuple[WaterfallSegment, ...]
    #: 可加段合计（= 毛利缺口，目标 − 实际）
    waterfall_total_cny: float
    gross_profit_shortfall_cny: float | None
    working_capital_shortfall_cny: float | None
    otif_shortfall: float | None
    profit_delta_vs_baseline_cny: float | None
    working_capital_delta_vs_baseline_cny: float | None
    otif_p10_delta_vs_baseline: float | None
    otif_p10: float | None
    working_capital_cny: float | None
    working_capital_cost_cny: float | None
    cost_structure: Mapping[str, float]
    actions: tuple[str, ...]
    gap_publishable: bool
    gap_gate_reason: str
    kpi_publishable: bool | None
    kpi_gate_reason: str
    notes: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "label": self.label,
            "business_status": self.business_status,
            "metrics": [item.as_dict() for item in self.metrics],
            "waterfall": [item.as_dict() for item in self.waterfall],
            "waterfall_total_cny": self.waterfall_total_cny,
            "gross_profit_shortfall_cny": self.gross_profit_shortfall_cny,
            "working_capital_shortfall_cny": self.working_capital_shortfall_cny,
            "otif_shortfall": self.otif_shortfall,
            "profit_delta_vs_baseline_cny": self.profit_delta_vs_baseline_cny,
            "working_capital_delta_vs_baseline_cny": self.working_capital_delta_vs_baseline_cny,
            "otif_p10_delta_vs_baseline": self.otif_p10_delta_vs_baseline,
            "otif_p10": self.otif_p10,
            "working_capital_cny": self.working_capital_cny,
            "working_capital_cost_cny": self.working_capital_cost_cny,
            "cost_structure": {k: float(v) for k, v in sorted(self.cost_structure.items())},
            "actions": list(self.actions),
            "gap_publishable": self.gap_publishable,
            "gap_gate_reason": self.gap_gate_reason,
            "kpi_publishable": self.kpi_publishable,
            "kpi_gate_reason": self.kpi_gate_reason,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class FinancialGapReport:
    """AOP 缺口报告：目标 + 1..N 张权衡卡。"""

    target: AopTarget
    cards: tuple[PlanTradeoffCard, ...]
    baseline_plan_id: str | None
    assumption_set_confirmed: bool
    on_track_tolerance: float
    at_risk_tolerance: float
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "target": self.target.as_dict(),
            "baseline_plan_id": self.baseline_plan_id,
            "assumption_set_confirmed": self.assumption_set_confirmed,
            "on_track_tolerance": self.on_track_tolerance,
            "at_risk_tolerance": self.at_risk_tolerance,
            "cards": [card.as_dict() for card in self.cards],
            "notes": list(self.notes),
        }


# ---------------------------------------------------------------------------
# 计算
# ---------------------------------------------------------------------------


def _metric_gap(
    metric: str,
    target_value: float | None,
    actual_value: float | None,
    on_track_tolerance: float,
    at_risk_tolerance: float,
) -> MetricGap:
    direction = _METRIC_DIRECTIONS[metric]
    label = _METRIC_LABELS[metric]
    if target_value is None:
        return MetricGap(metric, direction, None, actual_value, None, None, STATUS_UNKNOWN, "未设 AOP 目标，不判定")
    if actual_value is None:
        return MetricGap(metric, direction, float(target_value), None, None, None, STATUS_UNKNOWN, "缺少实际值，无法判定")

    target = float(target_value)
    actual = float(actual_value)
    shortfall = (target - actual) if direction == HIGHER_IS_BETTER else (actual - target)
    if abs(target) <= _TOLERANCE:
        status = STATUS_ON_TRACK if shortfall <= 0.0 else STATUS_GAP_EXCEEDED
        return MetricGap(
            metric,
            direction,
            target,
            actual,
            shortfall,
            None,
            status,
            "目标为 0，按绝对缺口判定（不计算比例）",
        )

    ratio = shortfall / abs(target)
    if ratio <= on_track_tolerance:
        status = STATUS_ON_TRACK
    elif ratio <= at_risk_tolerance:
        status = STATUS_AT_RISK
    else:
        status = STATUS_GAP_EXCEEDED
    return MetricGap(metric, direction, target, actual, shortfall, ratio, status, f"{label}口径判定")


def _waterfall(target: AopTarget, plan: PlanFinancials) -> tuple[WaterfallSegment, ...]:
    """毛利缺口可加分解 + 非可加对照项（营运资金占用、OTIF 下界）。"""
    segments: list[WaterfallSegment] = []
    gp_target = target.gross_profit_cny
    gp_actual = plan.gross_profit_cny
    rev_target = target.revenue_cny
    rev_actual = plan.revenue_cny
    basis_revenue = (
        "收入取 NO-L3 revenue 表 revenue_cny；"
        "毛利 = 收入 − cost_breakdown 全部成本科目合计（已剔除「收入」负项）"
    )

    if gp_target is not None and gp_actual is not None:
        total = float(gp_target) - float(gp_actual)
        if (
            rev_target is None
            or rev_actual is None
            or float(rev_actual) <= _TOLERANCE
            or float(rev_target) <= _TOLERANCE
        ):
            segments.append(
                WaterfallSegment(
                    key="gross_profit_gap",
                    label="毛利缺口（未分解）",
                    unit="CNY",
                    amount=total,
                    basis=basis_revenue,
                    note="缺少可用的收入口径（目标或实际收入缺失 / 为 0），不做收入效应与毛利率效应分解",
                )
            )
        else:
            actual_margin = float(gp_actual) / float(rev_actual)
            target_margin = float(gp_target) / float(rev_target)
            revenue_effect = (float(rev_target) - float(rev_actual)) * actual_margin
            margin_effect = float(rev_target) * (target_margin - actual_margin)
            segments.append(
                WaterfallSegment(
                    key="revenue_effect",
                    label="收入效应（Δ收入 × 实际毛利率）",
                    unit="CNY",
                    amount=revenue_effect,
                    basis=basis_revenue,
                    note="AOP 未给目标销量，收入效应不拆量 / 价",
                )
            )
            segments.append(
                WaterfallSegment(
                    key="margin_effect",
                    label="毛利率效应（目标收入 × Δ毛利率）",
                    unit="CNY",
                    amount=margin_effect,
                    basis=basis_revenue,
                )
            )
            residual = total - (revenue_effect + margin_effect)
            if abs(residual) > _RESIDUAL_TOLERANCE:
                segments.append(
                    WaterfallSegment(
                        key="decomposition_residual",
                        label="分解残差",
                        unit="CNY",
                        amount=residual,
                        basis=basis_revenue,
                        note="浮点残差，显式保留以保证瀑布可加项合计等于毛利缺口",
                    )
                )

    if target.working_capital_cny is not None and plan.working_capital_cny is not None:
        segments.append(
            WaterfallSegment(
                key="working_capital_delta",
                label="库存资金占用差额（实际 − 目标上限）",
                unit="CNY",
                amount=float(plan.working_capital_cny) - float(target.working_capital_cny),
                additive=False,
                basis="NO-L3 working_capital 表 ending_qty × unit_value_cny（按期间汇总后时间加权平均）",
                note="非可加项，不计入毛利缺口合计",
            )
        )

    if target.otif_ratio is not None and plan.otif_p10 is not None:
        segments.append(
            WaterfallSegment(
                key="otif_p10_gap",
                label="OTIF 风险下界差额（目标 − P10）",
                unit="RATIO",
                amount=float(target.otif_ratio) - float(plan.otif_p10),
                additive=False,
                basis="DES otif_band.p10",
                note="非可加项；OTIF 取 DES P10 作为交付风险下界，NO service_level 仅为代理指标",
            )
        )

    return tuple(segments)


def _top_cost_item(cost_structure: Mapping[str, float]) -> tuple[str, float] | None:
    positives = [(str(key), float(value)) for key, value in cost_structure.items() if float(value) > 0.0]
    if not positives:
        return None
    return max(positives, key=lambda item: item[1])


def _pct(ratio: float | None) -> str:
    return "n/a" if ratio is None else f"{ratio:.2%}"


def _actions(
    target: AopTarget,
    plan: PlanFinancials,
    metrics: Mapping[str, MetricGap],
) -> tuple[str, ...]:
    """确定性规则生成行动建议（非 AI，可复算）。"""
    actions: list[str] = []
    gp = metrics[METRIC_GROSS_PROFIT]
    if gp.status in (STATUS_AT_RISK, STATUS_GAP_EXCEEDED) and gp.shortfall is not None:
        top = _top_cost_item(plan.cost_structure)
        detail = f"；成本结构中占比最高项：{top[0]}（{top[1]:,.2f} CNY）" if top else ""
        actions.append(
            f"毛利缺口 {gp.shortfall:,.2f} CNY（占目标 {_pct(gp.shortfall_ratio)}）："
            f"复核收入单价登记与成本结构{detail}"
        )
    revenue = metrics[METRIC_REVENUE]
    if revenue.status in (STATUS_AT_RISK, STATUS_GAP_EXCEEDED) and revenue.shortfall is not None:
        actions.append(
            f"收入缺口 {revenue.shortfall:,.2f} CNY（占目标 {_pct(revenue.shortfall_ratio)}）："
            "复核需求口径与售价覆盖范围"
        )
    working_capital = metrics[METRIC_WORKING_CAPITAL]
    if (
        working_capital.status in (STATUS_AT_RISK, STATUS_GAP_EXCEEDED)
        and working_capital.shortfall is not None
    ):
        actions.append(
            f"库存资金占用超出目标 {working_capital.shortfall:,.2f} CNY：复核期末库存、批量与班次策略"
        )
    otif = metrics[METRIC_OTIF]
    if otif.status in (STATUS_AT_RISK, STATUS_GAP_EXCEEDED) and otif.shortfall is not None:
        actions.append(
            f"交付风险下界 OTIF P10={float(plan.otif_p10 or 0.0):.2%} 低于目标 "
            f"{float(target.otif_ratio or 0.0):.2%}：复核安全库存、断供与提前期波动"
        )
    if not actions:
        actions.append("已设目标的各项口径均达标，维持当前方案并留痕")
    return tuple(actions)


def _business_status(metrics: Sequence[MetricGap]) -> str:
    judged = [item.status for item in metrics if item.status != STATUS_UNKNOWN]
    if not judged:
        return STATUS_UNKNOWN
    return max(judged, key=lambda status: _STATUS_RANK[status])


def _dedupe(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def evaluate_financial_gap(
    target: AopTarget,
    plans: Sequence[PlanFinancials],
    *,
    baseline_plan_id: str | None = None,
    on_track_tolerance: float = 0.0,
    at_risk_tolerance: float = 0.05,
    assumption_set_confirmed: bool = False,
) -> FinancialGapReport:
    """按 AOP 目标评估 1..N 套已解方案，输出缺口瀑布与权衡卡。

    ``on_track_tolerance`` / ``at_risk_tolerance`` 为**相对目标**的缺口比例阈值：
    ``shortfall_ratio <= on_track_tolerance`` 记 ``ON_TRACK``，
    ``<= at_risk_tolerance`` 记 ``AT_RISK``，超出记 ``GAP_EXCEEDED``。
    """
    if not plans:
        raise ValueError("至少需要 1 套已解方案")
    if float(on_track_tolerance) < 0 or float(at_risk_tolerance) < 0:
        raise ValueError("缺口比例阈值不能为负")
    if float(at_risk_tolerance) < float(on_track_tolerance):
        raise ValueError("at_risk_tolerance 不得小于 on_track_tolerance")

    plan_ids = [str(plan.plan_id) for plan in plans]
    if len(set(plan_ids)) != len(plan_ids):
        raise ValueError(f"方案 plan_id 必须唯一：{plan_ids}")
    if baseline_plan_id is not None and str(baseline_plan_id) not in plan_ids:
        raise ValueError(f"baseline_plan_id 未在方案列表中：{baseline_plan_id}")

    baseline = next((plan for plan in plans if str(plan.plan_id) == str(baseline_plan_id)), None)
    target_values = target.as_dict()

    cards: list[PlanTradeoffCard] = []
    for plan in plans:
        metrics_map = {
            metric: _metric_gap(
                metric,
                target_values[metric],
                getattr(plan, _METRIC_PLAN_ATTRS[metric]),
                float(on_track_tolerance),
                float(at_risk_tolerance),
            )
            for metric in _METRIC_DIRECTIONS
        }
        metrics = tuple(metrics_map[metric] for metric in _METRIC_DIRECTIONS)
        waterfall = _waterfall(target, plan)

        reasons: list[str] = []
        for metric, label in _METRIC_LABELS.items():
            if target_values[metric] is None:
                continue
            gap = metrics_map[metric]
            caliber_reason = str(plan.caliber_gaps.get(metric) or "").strip()
            if caliber_reason:
                # 口径残缺优先：即使 actual 有值（0 / 部分正值）也必须阻断发布
                reasons.append(caliber_reason)
            if gap.actual is None:
                reasons.append(f"{label}缺少实际值，无法判定 AOP 缺口")
        reasons = _dedupe(reasons)

        cards.append(
            PlanTradeoffCard(
                plan_id=str(plan.plan_id),
                label=plan.label,
                business_status=_business_status(metrics),
                metrics=metrics,
                waterfall=waterfall,
                waterfall_total_cny=float(sum(item.amount for item in waterfall if item.additive)),
                gross_profit_shortfall_cny=metrics_map[METRIC_GROSS_PROFIT].shortfall,
                working_capital_shortfall_cny=metrics_map[METRIC_WORKING_CAPITAL].shortfall,
                otif_shortfall=metrics_map[METRIC_OTIF].shortfall,
                profit_delta_vs_baseline_cny=_delta(
                    plan.gross_profit_cny, None if baseline is None else baseline.gross_profit_cny
                ),
                working_capital_delta_vs_baseline_cny=_delta(
                    plan.working_capital_cny, None if baseline is None else baseline.working_capital_cny
                ),
                otif_p10_delta_vs_baseline=_delta(
                    plan.otif_p10, None if baseline is None else baseline.otif_p10
                ),
                otif_p10=plan.otif_p10,
                working_capital_cny=plan.working_capital_cny,
                working_capital_cost_cny=plan.working_capital_cost_cny,
                cost_structure=dict(plan.cost_structure),
                actions=_actions(target, plan, metrics_map),
                gap_publishable=not reasons,
                gap_gate_reason="；".join(reasons),
                kpi_publishable=plan.kpi_publishable,
                kpi_gate_reason=plan.kpi_gate_reason,
                notes=tuple(plan.notes),
            )
        )

    notes = [
        "缺口口径：shortfall > 0 表示未达标；瀑布可加项合计 = 毛利缺口（目标 − 实际）",
        "经营缺口是业务事实，不改写 NoPlanResult.kpi_publishable；口径残缺只输出 gap_publishable / gap_gate_reason",
        "OTIF 以 DES otif_band P10 为交付风险下界；NO service_level 仅为代理指标",
    ]
    if not assumption_set_confirmed:
        notes.append("assumption_set_confirmed=false：无状态沙盘试算，未经过假设集版本确认门禁")

    return FinancialGapReport(
        target=target,
        cards=tuple(cards),
        baseline_plan_id=None if baseline_plan_id is None else str(baseline_plan_id),
        assumption_set_confirmed=bool(assumption_set_confirmed),
        on_track_tolerance=float(on_track_tolerance),
        at_risk_tolerance=float(at_risk_tolerance),
        notes=tuple(notes),
    )


def _delta(value: float | None, baseline_value: float | None) -> float | None:
    if value is None or baseline_value is None:
        return None
    return float(value) - float(baseline_value)


# ---------------------------------------------------------------------------
# NO 结果 / DES 摘要适配
# ---------------------------------------------------------------------------


def _sum_column(frame: pd.DataFrame, column: str) -> float | None:
    if column not in frame.columns:
        return None
    try:
        series = pd.to_numeric(frame[column], errors="raise")
    except (TypeError, ValueError):
        return None
    return float(series.sum())


def _band_value(band: Any, key: str) -> float | None:
    if not isinstance(band, Mapping):
        return None
    value = band.get(key)
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _add_caliber(caliber: dict[str, str], metric: str, reason: str) -> None:
    """登记口径残缺原因（同指标多条以「；」拼接，不覆盖已有原因）。"""
    existing = caliber.get(metric)
    if not existing:
        caliber[metric] = reason
        return
    if reason in existing:
        return
    caliber[metric] = f"{existing}；{reason}"


def _time_weighted_occupancy(per_period: pd.DataFrame) -> float | None:
    """按 ``period_days`` 做时间加权平均；缺天数（或非正）时按期间数求均值。

    库存资金占用是**存量**：逐期全网占用额不能直接全表求和（否则等于把各期存量
    重复累加），必须先按 ``period`` 汇总再做时间加权。
    """
    if per_period.empty:
        return None
    occupancy = pd.to_numeric(per_period["occupancy"], errors="raise").astype(float)
    days: pd.Series | None = None
    if "period_days" in per_period.columns:
        try:
            candidate = pd.to_numeric(per_period["period_days"], errors="raise").astype(float)
        except (TypeError, ValueError):
            candidate = None
        if candidate is not None and bool((candidate > 0).all()):
            days = candidate
    if days is None or float(days.sum()) <= _TOLERANCE:
        return float(occupancy.mean())
    return float((occupancy * days).sum() / float(days.sum()))


def _occupancy_from_working_capital(frame: pd.DataFrame) -> tuple[float | None, str]:
    """从 ``working_capital`` 明细按期间汇总期末库存货值并做时间加权平均。"""
    for column in ("period", "ending_qty", "unit_value_cny"):
        if column not in frame.columns:
            return None, f"营运资金口径残缺：working_capital 明细缺少 {column} 列"
    try:
        qty = pd.to_numeric(frame["ending_qty"], errors="raise").astype(float)
        value = pd.to_numeric(frame["unit_value_cny"], errors="raise").astype(float)
    except (TypeError, ValueError):
        return None, "营运资金口径残缺：working_capital 明细的 ending_qty / unit_value_cny 含非数值"

    work = pd.DataFrame({"period": frame["period"].astype(str), "occupancy": qty * value})
    if "period_days" in frame.columns:
        try:
            work["period_days"] = pd.to_numeric(frame["period_days"], errors="raise").astype(float)
        except (TypeError, ValueError):
            work = work.drop(columns=["period_days"])

    agg: dict[str, str] = {"occupancy": "sum"}
    if "period_days" in work.columns:
        # 同一期间内 period_days 应一致；取 max 仅为稳健，不改变正常口径
        agg["period_days"] = "max"
    grouped = work.groupby("period", as_index=False).agg(agg)
    return _time_weighted_occupancy(grouped), ""


def _occupancy_from_inventory(
    frame: pd.DataFrame,
    unit_values: Mapping[str, float],
) -> tuple[float | None, str]:
    """从 ``inventory`` 明细 + 传入 ``unit_values`` 计算库存资金占用额（存量）。"""
    for column in ("period", "sku_id", "ending_qty"):
        if column not in frame.columns:
            return None, f"营运资金口径残缺：inventory 明细缺少 {column} 列"
    try:
        lookup = {str(key): float(value) for key, value in unit_values.items()}
    except (TypeError, ValueError):
        return None, "营运资金口径残缺：unit_values 含非数值"
    if any(not math.isfinite(value) for value in lookup.values()):
        return None, "营运资金口径残缺：unit_values 含非有限数"

    skus = frame["sku_id"].astype(str)
    missing = sorted(set(skus) - set(lookup))
    if missing:
        return None, f"营运资金口径残缺：unit_values 未覆盖 SKU {missing}，库存资金占用额不可判定"
    try:
        qty = pd.to_numeric(frame["ending_qty"], errors="raise").astype(float)
    except (TypeError, ValueError):
        return None, "营运资金口径残缺：inventory 明细的 ending_qty 含非数值"

    work = pd.DataFrame(
        {"period": frame["period"].astype(str), "occupancy": qty * skus.map(lookup).astype(float)}
    )
    grouped = work.groupby("period", as_index=False).agg({"occupancy": "sum"})
    return _time_weighted_occupancy(grouped), ""


def plan_financials_from_no_result(
    result: NoPlanResult,
    *,
    plan_id: str,
    label: str = "",
    reconstruction: PathReconstruction | None = None,
    des_summary: Mapping[str, Any] | None = None,
    unit_values: Mapping[str, float] | None = None,
) -> PlanFinancials:
    """从已解 NO 结果（可选全路径还原 + DES 压测摘要）构造方案财务口径。

    **只读**：不改写 ``result`` 的任何字段（尤其不动 ``kpi_publishable`` /
    ``kpi_gate_reason``），不改写任何输入表。

    口径残缺一律记入 ``caliber_gaps``（中文原因），不静默按 0 顶替：

    * ``revenue`` 明细缺失 / 为空 / ``revenue_cny`` 列非数值 → 收入口径残缺；
    * 毛利无法核算全网经营利润（``cost_breakdown`` 为空且无非空全路径还原）→ 毛利口径残缺，
      **不退回** revenue 表的标准单位价差；
    * ``working_capital`` 明细缺失（``wacc_annual_rate = 0`` 时不产出）且未提供
      ``inventory`` + ``unit_values`` → 库存资金占用口径残缺；
    * 未提供 DES ``otif_band`` → OTIF 口径残缺（不以 NO ``service_level`` 顶替）。
    """
    tables = getattr(result, "tables", None) or {}
    caliber: dict[str, str] = {}
    notes: list[str] = []

    detail = getattr(reconstruction, "path_detail", None) if reconstruction is not None else None
    if not isinstance(detail, pd.DataFrame):
        detail = None

    revenue_cny: float | None = None
    revenue_frame = tables.get("revenue")
    if not isinstance(revenue_frame, pd.DataFrame) or revenue_frame.empty:
        _add_caliber(
            caliber,
            METRIC_REVENUE,
            "财务口径残缺：结果包缺少非空 revenue 明细"
            "（IR 未登记收入单价或未覆盖任何需求行时该表不产出 / 为空），收入不可用作 AOP 缺口",
        )
    else:
        revenue_cny = _sum_column(revenue_frame, "revenue_cny")
        if revenue_cny is None:
            _add_caliber(
                caliber,
                METRIC_REVENUE,
                "财务口径残缺：revenue 明细缺少 revenue_cny 列或含非数值",
            )

    if reconstruction is not None:
        for note in getattr(reconstruction, "notes", ()) or ():
            if "收入单价" in str(note):
                reason = f"财务口径残缺：{note}"
                for metric in (METRIC_REVENUE, METRIC_GROSS_PROFIT):
                    _add_caliber(caliber, metric, reason)
                notes.append(str(note))
                break

    # ---- 毛利：真实全网经营利润 = 收入 − 全部网络成本（显式剔除「收入」负项） ----
    from engine.no.modules.tariffs_and_finance import (  # 局部导入：纯后处理模块不拉起全部 NO 模块
        REVENUE_LABEL,
    )

    gross_profit_cny: float | None = None
    breakdown = getattr(result, "cost_breakdown", None) or {}
    if breakdown:
        try:
            total_network_cost = float(
                sum(float(value) for key, value in breakdown.items() if str(key) != REVENUE_LABEL)
            )
        except (TypeError, ValueError):
            _add_caliber(
                caliber,
                METRIC_GROSS_PROFIT,
                "毛利口径残缺：cost_breakdown 含非数值科目，无法核算全网经营利润",
            )
        else:
            if revenue_cny is None:
                _add_caliber(
                    caliber,
                    METRIC_GROSS_PROFIT,
                    "毛利口径残缺：缺少收入口径（revenue 明细），无法核算全网经营利润",
                )
            else:
                gross_profit_cny = float(revenue_cny) - total_network_cost
                notes.append(
                    "毛利口径：revenue_cny − cost_breakdown 全部成本科目合计"
                    "（已剔除「收入」负项，MIN_COST 与 MAX_PROFIT 均适用），非标准单位价差"
                )
    elif detail is not None and not detail.empty:
        total = _sum_column(detail, "profit_cny")
        if total is None:
            _add_caliber(
                caliber,
                METRIC_GROSS_PROFIT,
                "毛利口径残缺：全路径还原 path_detail 缺少 profit_cny 列或含非数值",
            )
        else:
            gross_profit_cny = total
            notes.append("毛利口径：cost_breakdown 为空，取全路径还原 path_detail.profit_cny 合计")
    else:
        _add_caliber(
            caliber,
            METRIC_GROSS_PROFIT,
            "毛利口径残缺：cost_breakdown 为空且未提供非空全路径还原，"
            "无法核算全网经营利润（不退回标准单位价差）",
        )

    # ---- 库存资金占用（存量，按期间时间加权）+ 营运资金成本（流量，全期合计） ----
    working_capital_cny: float | None = None
    working_capital_cost_cny: float | None = None
    wc_frame = tables.get("working_capital")
    if isinstance(wc_frame, pd.DataFrame) and not wc_frame.empty:
        working_capital_cny, reason = _occupancy_from_working_capital(wc_frame)
        if reason:
            _add_caliber(caliber, METRIC_WORKING_CAPITAL, reason)
        else:
            working_capital_cost_cny = _sum_column(wc_frame, "working_capital_cost_cny")
            notes.append(
                "库存资金占用额口径：按 period 汇总期末库存货值后按 period_days 时间加权平均（存量）；"
                "营运资金成本为全期合计（流量）"
            )
    else:
        inventory_frame = tables.get("inventory")
        if (
            unit_values is not None
            and isinstance(inventory_frame, pd.DataFrame)
            and not inventory_frame.empty
        ):
            working_capital_cny, reason = _occupancy_from_inventory(inventory_frame, unit_values)
            if reason:
                _add_caliber(caliber, METRIC_WORKING_CAPITAL, reason)
            else:
                notes.append(
                    "库存资金占用额口径：wacc_annual_rate = 0 无 working_capital 明细，"
                    "按 inventory 期末数量 × 传入 unit_values 逐期汇总后按期间数求均值（存量）；"
                    "营运资金成本未计"
                )
        else:
            _add_caliber(
                caliber,
                METRIC_WORKING_CAPITAL,
                "营运资金口径残缺：结果包缺少 working_capital 明细"
                "（wacc_annual_rate = 0 时该表不产出），且未提供 inventory + unit_values 口径，"
                "库存资金占用额不可判定",
            )

    cost_structure: dict[str, float] = {}
    if detail is not None and not detail.empty:
        for column in _COST_COLUMNS:
            total = _sum_column(detail, column)
            if total is not None:
                cost_structure[column] = total

    otif_band = des_summary.get("otif_band") if isinstance(des_summary, Mapping) else None
    ttr_band = des_summary.get("ttr_band") if isinstance(des_summary, Mapping) else None
    otif_p10 = _band_value(otif_band, "p10")
    otif_p50 = _band_value(otif_band, "p50")
    otif_p90 = _band_value(otif_band, "p90")
    ttr_p90_days = _band_value(ttr_band, "p90_days")
    if otif_p10 is None:
        caliber[METRIC_OTIF] = (
            "交付口径残缺：未提供 DES 压测结果（otif_band），OTIF 目标不可判定；不以 NO service_level 顶替"
        )

    return PlanFinancials(
        plan_id=str(plan_id),
        label=label,
        revenue_cny=revenue_cny,
        gross_profit_cny=gross_profit_cny,
        working_capital_cny=working_capital_cny,
        working_capital_cost_cny=working_capital_cost_cny,
        otif_p10=otif_p10,
        otif_p50=otif_p50,
        otif_p90=otif_p90,
        ttr_p90_days=ttr_p90_days,
        cost_structure=cost_structure,
        caliber_gaps=caliber,
        kpi_publishable=getattr(result, "kpi_publishable", None),
        kpi_gate_reason=str(getattr(result, "kpi_gate_reason", "") or ""),
        notes=tuple(notes),
    )
