"""产能调整阻尼计价与 5 天工作制产线周产能核算规则（自 engine/solvers/interplant_fast.py 迁出）。

Phase 1 范围：只迁出两条纯规则——统一工作制口径下的产线周可用产能、以及产能调整惩罚单价，
供迁移后的 ``engine/sop/interplant.py`` 与后续 NO-L1 复用；不含求解器装配与变量构造。
"""

from __future__ import annotations

from engine.adapters._calendar import weekly_nominal_hours

DEFAULT_CAPACITY_ADJUST_PENALTY_CNY_PER_HOUR = 180.0
"""产能调整惩罚默认单价（元/产能小时），用于抑制多轮迭代之间的产能在产线之间来回搬运。"""

MIN_LINE_WEEK_CAPACITY_HOURS = 1.0
"""单条产线单周可用产能下限（小时），避免事件折减后产能归零导致模型不可行。"""


def line_week_capacity_hours(
    daily_shift_hours: float,
    workdays_per_week: float | None = None,
    effective_cap_ratio: float = 0.96,
    availability: float = 1.0,
) -> float:
    """按统一工作制口径计算单条产线单周可用产能小时。

    周名义工时 = 日班次工时 × 每周工作天数（``workdays_per_week=None`` 时取全局默认 5 天工作制），
    再乘以车间回流的 ``effective_cap_ratio`` 与事件可用度 ``availability``，并保留 1 小时下限。
    """
    nominal = weekly_nominal_hours(daily_shift_hours, workdays_per_week)
    return max(MIN_LINE_WEEK_CAPACITY_HOURS, nominal * float(effective_cap_ratio) * float(availability))


def capacity_adjust_penalty_cny_per_unit(
    penalty_cny_per_hour: float,
    hours_per_unit: float,
) -> float:
    """产能调整惩罚单价：每单位产量的负荷变动按产能小时计价（元/件）。"""
    return float(penalty_cny_per_hour) * float(hours_per_unit)
