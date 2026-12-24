"""运行入口统一硬门禁（HTTP 层）。

所有求解 / 仿真 / 标定入口在读取场景前必须调用 :func:`enforce_run_gate`；
未通过时返回 409 / 422 并附带单元格级 ``ValidationReport``。
**不接受任何“强制运行 / skip_gate”参数**：请求体中的额外字段一律不参与判定。
"""

from __future__ import annotations

from fastapi import HTTPException

from engine.run_gate import RunGateDecision, evaluate_run_gate
from web.api.config import AppConfig


def enforce_run_gate(cfg: AppConfig, project_id: str, scenario_id: str) -> RunGateDecision:
    """运行入口前置硬门禁：未通过即抛 409 / 422（附单元格级报告），通过时返回判定结果。"""
    try:
        decision = evaluate_run_gate(cfg.project_db, project_id, scenario_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not decision.passed:
        raise HTTPException(status_code=decision.status_code, detail=decision.to_dict())
    return decision
