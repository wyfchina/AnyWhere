"""Phase 1 解耦单测：产能调整阻尼计价与 5 天工作制产线周产能（engine/no/modules/capacity_damping.py）。

两条规则自 engine/solvers/interplant_fast.py 迁出，供迁移后的 engine/sop/interplant.py
与后续 NO-L1 复用；本文件只校验纯函数口径，不涉及求解器装配。
"""

from __future__ import annotations

import pytest

from engine.adapters._calendar import DEFAULT_WORKDAYS_PER_WEEK, weekly_nominal_hours
from engine.no.modules.capacity_damping import (
    DEFAULT_CAPACITY_ADJUST_PENALTY_CNY_PER_HOUR,
    MIN_LINE_WEEK_CAPACITY_HOURS,
    capacity_adjust_penalty_cny_per_unit,
    line_week_capacity_hours,
)


def test_default_penalty_constant_keeps_legacy_value() -> None:
    """默认惩罚单价沿用迁移前的 180 元/产能小时，保证历史标定结果可比。"""
    assert DEFAULT_CAPACITY_ADJUST_PENALTY_CNY_PER_HOUR == pytest.approx(180.0)


def test_line_week_capacity_hours_defaults_to_five_day_week() -> None:
    """未显式给工作制时按全局默认 5 天工作制折算周产能。"""
    assert DEFAULT_WORKDAYS_PER_WEEK == pytest.approx(5.0)
    assert line_week_capacity_hours(16.0) == pytest.approx(16.0 * 5.0 * 0.96)
    assert line_week_capacity_hours(16.0, 7) == pytest.approx(16.0 * 7.0 * 0.96)


def test_line_week_capacity_hours_applies_ratio_and_availability() -> None:
    """车间回流的有效产能比与事件可用度都参与折减。"""
    assert line_week_capacity_hours(16.0, effective_cap_ratio=0.5, availability=0.5) == pytest.approx(20.0)
    assert line_week_capacity_hours(16.0, 5, effective_cap_ratio=1.0, availability=1.0) == pytest.approx(80.0)


def test_line_week_capacity_hours_keeps_floor() -> None:
    """极端折减下保留 1 小时下限，避免产能归零导致模型不可行。"""
    assert MIN_LINE_WEEK_CAPACITY_HOURS == pytest.approx(1.0)
    assert line_week_capacity_hours(1.0, effective_cap_ratio=0.01, availability=0.01) == pytest.approx(
        MIN_LINE_WEEK_CAPACITY_HOURS
    )


def test_line_week_capacity_hours_matches_calendar_nominal() -> None:
    """与 L1/网络层共用的日历口径逐值对齐（weekly_nominal_hours 为唯一真源）。"""
    for daily in (8.0, 16.0, 24.0):
        for workdays in (None, 5, 6, 7):
            expected = max(
                MIN_LINE_WEEK_CAPACITY_HOURS,
                weekly_nominal_hours(daily, workdays) * 0.96,
            )
            assert line_week_capacity_hours(daily, workdays) == pytest.approx(expected)


def test_capacity_adjust_penalty_cny_per_unit_scales_with_hours() -> None:
    """每单位产量的负荷变动按产能小时计价：惩罚单价 = 元/小时 × 小时/件。"""
    assert capacity_adjust_penalty_cny_per_unit(180.0, 0.5) == pytest.approx(90.0)
    assert capacity_adjust_penalty_cny_per_unit(0.0, 2.0) == pytest.approx(0.0)
    assert capacity_adjust_penalty_cny_per_unit(
        DEFAULT_CAPACITY_ADJUST_PENALTY_CNY_PER_HOUR, 0.0
    ) == pytest.approx(0.0)
