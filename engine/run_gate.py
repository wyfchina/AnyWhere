"""P3.3 运行前输入硬门禁（零绕过）：确定性输入快照哈希 + 统一校验 + 确认状态。

判定口径（``docs/implementation-plan.md`` 运行门禁红线、``docs/no-first-architecture-v2.md`` §5.3）：

- 存在任一 ``ERROR``（统一校验服务执行规范字段模型规则）→ 拒绝（422）；
- 存在 ``csv_sync_pending``（案例 CSV 回写失败待同步）→ 拒绝（409）；
- 当前输入数据的确定性快照哈希与 ``scenario_confirmations`` 不一致
  （未确认 / 确认之后又被修改）→ 拒绝（409）。

本模块只负责判定与确认落库，**不提供任何“强制运行 / 跳过门禁”参数**；
``WARNING`` 只展示与留痕，不作为放行依据。

输入快照哈希覆盖：16 张主数据表、产线班次阶梯（Q8-A）、库存策略配置四张表
（扩展 / 分配 / 模板库 / 保底）、NO-L2/L3 规范表 11 张（2.5a Q8-A）与情景参数
（分期需求乘子、路径 CO₂ 系数）。
行序与列序不影响哈希；数值按最短可往返表示规范化。

口径版本：``HASH_VERSION`` 自 ``p33-input-v1`` 升至 ``p33-input-v2``（新增覆盖 11 张 NO 表），
旧确认记录会因哈希不等被判定为「确认之后已被修改」，必须重新确认输入版本。
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from engine import schema_registry as registry
from engine.scenario_loader import CaseBundle
from engine.storage.repository import (
    NO_SCENARIO_TABLE_NAMES,
    PRODUCTION_SHIFT_TIERS_TABLE,
    VALID_SCENARIO_TABLES,
    audit_case_bundle_report,
    get_csv_sync_states,
    get_scenario_confirmation,
    load_bundle_from_db,
    load_inventory_policy_config,
    load_no_scenario_tables,
    load_production_shift_tiers,
    save_scenario_confirmation,
)
from engine.validation_service import InputValidationReport, validate_frame, validate_scenario_overlay

#: 哈希口径版本：口径变化必须递增，避免旧确认记录被误判为“仍然有效”
#: v2（2.5a）：新增覆盖 NO-L2/L3 规范表 11 张
HASH_VERSION = "p33-input-v2"

REASON_OK = "OK"
REASON_VALIDATION_ERROR = "VALIDATION_ERROR"
REASON_CSV_SYNC_PENDING = "CSV_SYNC_PENDING"
REASON_NOT_CONFIRMED = "NOT_CONFIRMED"
REASON_DATA_CHANGED = "DATA_CHANGED"

#: 阻断原因 → HTTP 状态码（422 = 输入不合法；409 = 状态冲突）
_STATUS_BY_REASON: dict[str, int] = {
    REASON_OK: 200,
    REASON_VALIDATION_ERROR: 422,
    REASON_CSV_SYNC_PENDING: 409,
    REASON_NOT_CONFIRMED: 409,
    REASON_DATA_CHANGED: 409,
}

_POLICY_CONFIG_KEYS: tuple[str, ...] = ("extensions", "assignments", "templates", "floors")


# ---------------------------------------------------------------------------
# 确定性规范化（哈希口径）
# ---------------------------------------------------------------------------
def _canonical_scalar(value: Any) -> Any:
    """把任意标量规范化为可稳定序列化的形式（None / bool / int / 字符串化浮点 / ISO 时间 / JSON 结构）。"""
    if value is None:
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        num = float(value)
        if math.isnan(num) or math.isinf(num):
            return None
        return repr(0.0 if num == 0.0 else num)
    if isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.isoformat()
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, np.ndarray):
        return [_canonical_scalar(item) for item in value.tolist()]
    if isinstance(value, (dict, list, tuple)):
        return json.loads(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return str(value)


def _row_sort_key(row: dict[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _canonical_rows(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按“列名排序 + 行内容排序”规范化一组记录，使行序与列序不影响哈希。"""
    rows = [{str(key): _canonical_scalar(val) for key, val in rec.items()} for rec in records]
    rows.sort(key=_row_sort_key)
    return rows


def _canonical_frame(df: pd.DataFrame | None) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []
    return _canonical_rows(df.to_dict("records"))


# ---------------------------------------------------------------------------
# 输入装载、校验与哈希
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _ScenarioInputs:
    bundle: CaseBundle
    shift_tiers: pd.DataFrame
    policy_config: dict[str, Any]
    no_tables: dict[str, pd.DataFrame]


def _load_inputs(db_url_or_path: str | Path, project_id: str, scenario_id: str) -> _ScenarioInputs:
    return _ScenarioInputs(
        bundle=load_bundle_from_db(db_url_or_path, project_id, scenario_id),
        shift_tiers=load_production_shift_tiers(db_url_or_path, project_id, scenario_id),
        policy_config=load_inventory_policy_config(db_url_or_path, project_id, scenario_id),
        no_tables=load_no_scenario_tables(db_url_or_path, project_id, scenario_id),
    )


def _hash_inputs(inputs: _ScenarioInputs) -> str:
    bundle = inputs.bundle
    payload = {
        "hash_version": HASH_VERSION,
        "tables": {name: _canonical_frame(getattr(bundle, name, None)) for name in VALID_SCENARIO_TABLES},
        PRODUCTION_SHIFT_TIERS_TABLE: _canonical_frame(inputs.shift_tiers),
        "inventory_policy": {
            key: _canonical_rows(list(inputs.policy_config.get(key) or []))
            for key in _POLICY_CONFIG_KEYS
        },
        "no_tables": {
            name: _canonical_frame(inputs.no_tables.get(name)) for name in NO_SCENARIO_TABLE_NAMES
        },
        "scenario_params": {
            "period_demand_multipliers": _canonical_scalar(bundle.period_demand_multipliers or {}),
            "path_co2_per_unit": _canonical_scalar(bundle.path_co2_per_unit or {}),
        },
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validate_inputs(inputs: _ScenarioInputs) -> InputValidationReport:
    """统一校验：已批准实体 + 遗留跨表体检 + Q8-A 班次阶梯 + NO-L2/L3 11 张表 + 情景参数。

    规则全部来自规范字段模型；NO 表的外键上下文取自同一情景的 ``CaseBundle``。
    """
    bundle = inputs.bundle
    report = audit_case_bundle_report(bundle)
    report.extend(
        validate_frame(
            PRODUCTION_SHIFT_TIERS_TABLE,
            inputs.shift_tiers,
            context={"production_lines": bundle.production_lines},
        )
    )
    no_context = {
        "sites": bundle.sites,
        "products": bundle.products,
        "transport_lanes": bundle.transport_lanes,
        "production_lines": bundle.production_lines,
    }
    for name in NO_SCENARIO_TABLE_NAMES:
        frame = inputs.no_tables.get(name)
        report.extend(validate_frame(name, frame if frame is not None else pd.DataFrame(), context=no_context))
    report.extend(
        validate_scenario_overlay(
            {
                "scenario_id": bundle.scenario_id,
                "description": bundle.scenario_description or "",
                "period_demand_multipliers": bundle.period_demand_multipliers or {},
                "path_co2_per_unit": bundle.path_co2_per_unit or {},
            }
        )
    )
    return report


def compute_input_data_hash(db_url_or_path: str | Path, project_id: str, scenario_id: str) -> str:
    """计算某情景当前输入数据的确定性快照哈希（SHA-256）。"""
    return _hash_inputs(_load_inputs(db_url_or_path, project_id, scenario_id))


def validate_scenario_inputs(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> InputValidationReport:
    """对某情景当前输入数据执行统一校验（含 Q8-A 班次阶梯与情景参数）。"""
    return _validate_inputs(_load_inputs(db_url_or_path, project_id, scenario_id))


# ---------------------------------------------------------------------------
# 门禁判定
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class RunGateDecision:
    """一次门禁判定的完整结果（含单元格级校验报告，供界面定位出错单元格）。"""

    project_id: str
    scenario_id: str
    passed: bool
    reason_code: str
    status_code: int
    message: str
    data_hash: str
    confirmed_data_hash: str | None
    confirmed_at: str | None
    error_count: int
    warning_count: int
    csv_sync_pending_tables: tuple[str, ...]
    report: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "scenario_id": self.scenario_id,
            "passed": self.passed,
            "reason_code": self.reason_code,
            "status_code": self.status_code,
            "message": self.message,
            "data_hash": self.data_hash,
            "confirmed_data_hash": self.confirmed_data_hash,
            "confirmed_at": self.confirmed_at,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "csv_sync_pending_tables": list(self.csv_sync_pending_tables),
            "report": self.report,
        }


def _message(reason: str, error_count: int, pending_tables: tuple[str, ...]) -> str:
    if reason == REASON_OK:
        return "输入版本已确认，可启动运行"
    if reason == REASON_VALIDATION_ERROR:
        return f"存在 {error_count} 项校验错误，运行已被阻断；请先在「模型数据与体检」修复出错单元格"
    if reason == REASON_CSV_SYNC_PENDING:
        return (
            f"存在 {len(pending_tables)} 张表的案例 CSV 待同步（回写失败），运行已被阻断；"
            "请先在「模型数据与体检」重试回写"
        )
    if reason == REASON_NOT_CONFIRMED:
        return "当前输入数据版本尚未确认，运行已被阻断；请先在「模型数据与体检」点击「确认输入版本」"
    return "输入数据在确认之后已被修改，运行已被阻断；请重新确认输入版本"


def _decision(
    *,
    project_id: str,
    scenario_id: str,
    reason: str,
    data_hash: str,
    confirmation: dict[str, Any] | None,
    report: InputValidationReport,
    pending_tables: tuple[str, ...],
) -> RunGateDecision:
    counts = report.counts()
    error_count = int(counts.get(registry.ERROR, 0))
    warning_count = int(counts.get(registry.WARNING, 0))
    return RunGateDecision(
        project_id=project_id,
        scenario_id=scenario_id,
        passed=reason == REASON_OK,
        reason_code=reason,
        status_code=_STATUS_BY_REASON[reason],
        message=_message(reason, error_count, pending_tables),
        data_hash=data_hash,
        confirmed_data_hash=str(confirmation["data_hash"]) if confirmation else None,
        confirmed_at=str(confirmation["confirmed_at"]) if confirmation and confirmation.get("confirmed_at") else None,
        error_count=error_count,
        warning_count=warning_count,
        csv_sync_pending_tables=pending_tables,
        report=report.to_dict(),
    )


def evaluate_run_gate(db_url_or_path: str | Path, project_id: str, scenario_id: str) -> RunGateDecision:
    """判定某情景当前输入数据是否允许启动运行（零绕过；不写库）。"""
    inputs = _load_inputs(db_url_or_path, project_id, scenario_id)
    report = _validate_inputs(inputs)
    report.log_warnings()
    data_hash = _hash_inputs(inputs)
    pending_tables = tuple(sorted(get_csv_sync_states(db_url_or_path, project_id, scenario_id)))
    confirmation = get_scenario_confirmation(db_url_or_path, project_id, scenario_id)

    if report.blocking:
        reason = REASON_VALIDATION_ERROR
    elif pending_tables:
        reason = REASON_CSV_SYNC_PENDING
    elif confirmation is None:
        reason = REASON_NOT_CONFIRMED
    elif confirmation.get("data_hash") != data_hash:
        reason = REASON_DATA_CHANGED
    else:
        reason = REASON_OK
    return _decision(
        project_id=project_id,
        scenario_id=scenario_id,
        reason=reason,
        data_hash=data_hash,
        confirmation=confirmation,
        report=report,
        pending_tables=pending_tables,
    )


def confirm_scenario_inputs(db_url_or_path: str | Path, project_id: str, scenario_id: str) -> RunGateDecision:
    """确认某情景当前输入数据版本（存在 ERROR 或 CSV 待同步时拒绝确认，不写库）。"""
    inputs = _load_inputs(db_url_or_path, project_id, scenario_id)
    report = _validate_inputs(inputs)
    report.log_warnings()
    data_hash = _hash_inputs(inputs)
    pending_tables = tuple(sorted(get_csv_sync_states(db_url_or_path, project_id, scenario_id)))

    if report.blocking or pending_tables:
        reason = REASON_VALIDATION_ERROR if report.blocking else REASON_CSV_SYNC_PENDING
        return _decision(
            project_id=project_id,
            scenario_id=scenario_id,
            reason=reason,
            data_hash=data_hash,
            confirmation=None,
            report=report,
            pending_tables=pending_tables,
        )

    record = save_scenario_confirmation(
        db_url_or_path,
        project_id,
        scenario_id,
        data_hash=data_hash,
        validation_summary={
            "hash_version": HASH_VERSION,
            "counts": report.counts(),
            "csv_sync_pending_tables": [],
        },
    )
    return _decision(
        project_id=project_id,
        scenario_id=scenario_id,
        reason=REASON_OK,
        data_hash=data_hash,
        confirmation=record,
        report=report,
        pending_tables=pending_tables,
    )


__all__ = [
    "HASH_VERSION",
    "REASON_CSV_SYNC_PENDING",
    "REASON_DATA_CHANGED",
    "REASON_NOT_CONFIRMED",
    "REASON_OK",
    "REASON_VALIDATION_ERROR",
    "RunGateDecision",
    "compute_input_data_hash",
    "confirm_scenario_inputs",
    "evaluate_run_gate",
    "validate_scenario_inputs",
]
