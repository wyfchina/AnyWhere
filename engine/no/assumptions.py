"""NO 显式假设的装配后校正（Phase 3 / 3.0-2）。

``engine.no.compiler_l1.attach_no_l1`` 追加的「未建模能力」假设行是在 NO-L1 时点写下的；
NO-L3 起停线/停供事件、供应商份额上下限、最小起订量与周桶粒度都可能已在 IR 中登记，
此时该行措辞过时。本模块按 IR **实际已登记**的能力改写该行：

* 一项相关能力都没登记 → **逐字不动**（返回原对象，既有证据的假设与输入指纹保持不变）；
* 已登记部分能力 → 该行只保留仍未建模的能力，并在其后追加一行「已建模能力」说明；
* 四项全部已登记 → 该行只保留 S&OP 层的「策略预设」（NO IR 不建模）。

「策略预设」是 S&OP 层概念（``engine.sop.contracts.STRATEGY_PRESETS``），NO IR 不建模，
因此始终留在未建模清单中，不做臆断。

注意：``assumptions`` 属于 ``NoModelInput.fingerprint()`` 的载荷（未被剔除），因此本模块
只在能力确已登记时改写——未登记时返回同一个 IR 对象，既有 L0/L1/L2/L3 证据逐字节不变。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from engine.no.ir import (
    BUCKET_TYPE_WEEK,
    RULE_TYPE_MOQ,
    RULE_TYPE_SHARE_BOUNDS,
    NoModelInput,
)

#: ``attach_no_l1`` 追加的过时假设行前缀（仅用于定位，不参与指纹剔除）
UNMODELED_PREFIX = "未建模能力："

#: 始终未建模的能力（NO IR 不承载 S&OP 层策略预设）
_ALWAYS_UNMODELED: tuple[str, ...] = ("策略预设",)


def _has_outage_windows(model_input: NoModelInput) -> bool:
    return bool(model_input.outage_windows)


def _has_share_bounds(model_input: NoModelInput) -> bool:
    return bool(model_input.share_bounds) or any(
        rule.rule_type == RULE_TYPE_SHARE_BOUNDS for rule in model_input.business_rules
    )


def _has_moq(model_input: NoModelInput) -> bool:
    return any(rule.rule_type == RULE_TYPE_MOQ for rule in model_input.business_rules)


def _has_weekly_buckets(model_input: NoModelInput) -> bool:
    return any(period.bucket_type == BUCKET_TYPE_WEEK for period in model_input.periods) or any(
        bucket.bucket_type == BUCKET_TYPE_WEEK for bucket in model_input.planning_buckets
    )


#: （能力名, 判定函数）——顺序与 ``attach_no_l1`` 原文一致
_CAPABILITIES: tuple[tuple[str, Callable[[NoModelInput], bool]], ...] = (
    ("停线/停供事件", _has_outage_windows),
    ("供应商份额上下限", _has_share_bounds),
    ("最小起订量", _has_moq),
    ("周桶粒度", _has_weekly_buckets),
)


def refresh_unmodeled_assumptions(model_input: NoModelInput) -> NoModelInput:
    """按 IR 实际已登记的能力改写「未建模能力」假设行；无需改写时返回原对象。"""
    assumptions = list(model_input.assumptions)
    index = next(
        (i for i, text in enumerate(assumptions) if text.startswith(UNMODELED_PREFIX)), None
    )
    if index is None:
        return model_input

    modeled = [name for name, check in _CAPABILITIES if check(model_input)]
    if not modeled:
        return model_input

    still_unmodeled = [name for name, check in _CAPABILITIES if not check(model_input)]
    still_unmodeled.extend(_ALWAYS_UNMODELED)
    assumptions[index] = (
        f"{UNMODELED_PREFIX}{'、'.join(still_unmodeled)}（按 NO-L3 商业规则与后续阶段处理）。"
    )
    assumptions.insert(
        index + 1,
        f"已建模能力：{'、'.join(modeled)}（NO-L3 已在 IR 中登记，3.0-2 起不再计入未建模能力）。",
    )
    return replace(model_input, assumptions=tuple(assumptions))
