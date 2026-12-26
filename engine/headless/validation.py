"""Phase 3 / 3.2：headless 无状态输入的统一校验（零 ``ERROR`` 硬门禁的判定来源）。

规则**唯一来源**仍是 :mod:`engine.schema_registry`（经 :mod:`engine.validation_service` 执行），
本模块只做组合：

1. 案例包已批准实体 + 遗留跨表体检 → :func:`engine.storage.repository.audit_case_bundle_report`；
2. 产线班次阶梯（带 ``production_lines`` 上下文）；
3. NO-L2/L3 规范表（11 张，带全量上下文以启用外键校验）。

**不存在任何绕过开关**：调用方即使在请求体里带了 ``skip_gate`` 之类的字段，也不会进入
本模块的判定——门禁只看校验报告里是否存在 ``ERROR``。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pandas as pd

from engine import schema_registry as reg
from engine.storage.repository import audit_case_bundle_report
from engine.validation_service import InputValidationReport, validate_frame


def _context_frames(bundle: Any, no_tables: Mapping[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """构造外键校验上下文：案例包已批准表 + NO 规范表。"""
    context: dict[str, pd.DataFrame] = {}
    for name in reg.APPROVED_TABLE_NAMES:
        frame = getattr(bundle, name, None)
        if isinstance(frame, pd.DataFrame):
            context[name] = frame
    for name, frame in (no_tables or {}).items():
        if isinstance(frame, pd.DataFrame):
            context[str(name)] = frame
    return context


def validate_case_inputs(
    bundle: Any,
    *,
    no_tables: Mapping[str, pd.DataFrame] | None = None,
    shift_tiers: pd.DataFrame | None = None,
) -> InputValidationReport:
    """对无状态输入执行全量校验，返回单元格级报告（``report.blocking`` 即门禁结论）。"""
    report = audit_case_bundle_report(bundle)

    tiers = shift_tiers if shift_tiers is not None else getattr(bundle, "production_shift_tiers", None)
    if isinstance(tiers, pd.DataFrame) and not tiers.empty:
        context: dict[str, pd.DataFrame] = {}
        lines = getattr(bundle, "production_lines", None)
        if isinstance(lines, pd.DataFrame):
            context["production_lines"] = lines
        report.extend(validate_frame("production_shift_tiers", tiers, context=context or None))

    tables = dict(no_tables or {})
    if tables:
        context = _context_frames(bundle, tables)
        for name in sorted(tables):
            frame = tables[name]
            if isinstance(frame, pd.DataFrame) and not frame.empty:
                report.extend(validate_frame(name, frame, context=context))
    return report


def report_payload(report: InputValidationReport) -> dict[str, Any]:
    """API 响应用的报告载荷（单元格级 issues + 计数 + 阻断结论）。"""
    payload = report.to_dict()
    payload["error_messages"] = report.error_messages()
    payload["warning_messages"] = report.warning_messages()
    return payload
