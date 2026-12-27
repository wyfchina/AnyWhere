"""Phase 4 / 4.1-2：商业假设集统一校验、版本哈希与确认门禁（零绕过）。

口径（``docs/no-first-phase4-design.md`` ADR-P4-06、拍板 5）：

- **规则唯一来源**：字段定义 / 枚举 / 校验规则一律登记在 ``engine/schema_registry.py``，
  执行统一走 ``engine/validation_service.py``（``coerce_rows`` + ``validate_frame``）；
  本模块与 API / CLI / SDK / MCP **不另写第二套校验**；
- **版本哈希**：覆盖假设集头 + 假设明细 + AOP 目标 + 站点取舍 + 运行口径参数五张表；
  行序与列序不影响哈希，数值按最短可往返表示规范化
  （复用 ``engine.run_gate`` 的规范化口径，避免第二份实现）；
- **有状态门禁**（正式批跑 / 正式缺口评估）：强制校验「版本哈希 + 确认记录」——
  存在 ``ERROR`` → ``422 VALIDATION_ERROR``；未确认 → ``409 NOT_CONFIRMED``；
  确认之后又被修改 → ``409 DATA_CHANGED``；**不提供任何强制绕过 / skip 参数**；
- **无状态沙盘试算**：只走零 ``ERROR`` 校验，不强制入库确认，输出显式标注
  ``assumption_set_confirmed = false``。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from engine import schema_registry as registry
from engine.no.postprocess.financial_gap import AopTarget
from engine.run_gate import _canonical_rows
from engine.storage.repository import (
    AOP_TARGET_TABLE,
    ASSUMPTION_DETAIL_TABLE,
    ASSUMPTION_RUN_PARAM_TABLE,
    ASSUMPTION_SET_TABLE,
    ASSUMPTION_SITE_STATE_TABLE,
    get_assumption_set_confirmation,
    load_business_assumption_set,
    save_assumption_set_confirmation,
)
from engine.validation_service import InputValidationReport, coerce_rows, validate_frame

#: 哈希口径版本：口径变化必须递增，避免旧确认记录被误判为「仍然有效」
#: 4.2-3：假设集表由三张扩到五张（新增站点取舍 / 运行口径参数），口径变化 → v2；
#: 升级后此前已确认的假设集会被判为 ``DATA_CHANGED``，需按新版本重新确认。
HASH_VERSION = "p423-assumption-v2"

REASON_OK = "OK"
REASON_VALIDATION_ERROR = "VALIDATION_ERROR"
REASON_NOT_CONFIRMED = "NOT_CONFIRMED"
REASON_DATA_CHANGED = "DATA_CHANGED"

#: 阻断原因 → HTTP 状态码（422 = 输入不合法；409 = 状态冲突）
_STATUS_BY_REASON: dict[str, int] = {
    REASON_OK: 200,
    REASON_VALIDATION_ERROR: 422,
    REASON_NOT_CONFIRMED: 409,
    REASON_DATA_CHANGED: 409,
}

#: 载荷键 → 规范表名（``assumption_set`` 为头表；其余为明细 / AOP 目标 / 站点取舍 / 运行口径参数）
_PAYLOAD_KEYS: dict[str, str] = {
    ASSUMPTION_SET_TABLE: "assumption_set",
    ASSUMPTION_DETAIL_TABLE: "assumptions",
    AOP_TARGET_TABLE: "aop_targets",
    ASSUMPTION_SITE_STATE_TABLE: "site_states",
    ASSUMPTION_RUN_PARAM_TABLE: "run_params",
}

#: 假设集规范表（顺序即哈希与校验顺序；与 registry.BUSINESS_ASSUMPTION_TABLE_NAMES 一致）
ASSUMPTION_TABLES: tuple[str, ...] = registry.BUSINESS_ASSUMPTION_TABLE_NAMES


class AssumptionPayloadError(ValueError):
    """假设集载荷结构不合法（表缺失 / 头表行数不为 1 等）。"""


def _table_columns(table: str) -> tuple[str, ...]:
    return tuple(field.name for field in registry.get_table(table).fields)


def _records(value: Any, *, table: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, pd.DataFrame):
        return value.to_dict("records")
    if isinstance(value, Mapping):
        return [dict(value)]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        rows: list[dict[str, Any]] = []
        for item in value:
            if not isinstance(item, Mapping):
                raise AssumptionPayloadError(f"{table} 必须是记录列表，实际为 {type(item).__name__}")
            rows.append(dict(item))
        return rows
    raise AssumptionPayloadError(f"{table} 必须是记录列表 / 单条记录 / DataFrame")


def _payload_records(payload: Mapping[str, Any], table: str) -> list[dict[str, Any]]:
    for key in (_PAYLOAD_KEYS[table], table):
        if key in payload:
            return _records(payload[key], table=table)
    return []


def _fk_only_report(frames: Mapping[str, pd.DataFrame]) -> InputValidationReport:
    """只保留外键问题（行级规则与主键重复已由 ``coerce_rows`` 报告，避免重复计数）。"""
    out = InputValidationReport()
    for table in ASSUMPTION_TABLES:
        frame = frames.get(table)
        if frame is None or frame.empty:
            continue
        report = validate_frame(table, frame, context=frames)
        for issue in report.issues:
            if issue.code == "E_FK_NOT_FOUND":
                out.issues.append(issue)
    return out


def normalize_assumption_frames(
    payload: Mapping[str, Any],
) -> tuple[dict[str, pd.DataFrame], InputValidationReport]:
    """按规范字段模型规范化并校验假设集载荷，返回 ``(五张表数据框, 报告)``。

    行级规则 / 主键重复 / 默认值回填由 ``coerce_rows`` 执行；外键由 ``validate_frame``
    执行并只保留 ``E_FK_NOT_FOUND``（不重复计数）。**不做任何规则二次定义**。
    """
    if not isinstance(payload, Mapping):
        raise AssumptionPayloadError("假设集载荷必须是对象")
    report = InputValidationReport()
    frames: dict[str, pd.DataFrame] = {}
    for table in ASSUMPTION_TABLES:
        rows = _payload_records(payload, table)
        frame, table_report = coerce_rows(table, rows, apply_defaults=True)
        report.extend(table_report)
        frames[table] = frame
    header_rows = len(frames[ASSUMPTION_SET_TABLE])
    if not report.blocking and header_rows != 1:
        raise AssumptionPayloadError(
            f"assumption_set（{ASSUMPTION_SET_TABLE}）必须恰好一行，实际 {header_rows} 行"
        )
    report.extend(_fk_only_report(frames))
    return frames, report


def validate_assumption_frames(frames: Mapping[str, pd.DataFrame]) -> InputValidationReport:
    """对已入库 / 已规范化的五张表执行完整统一校验（行级 + 主键 + 外键）。"""
    report = InputValidationReport()
    for table in ASSUMPTION_TABLES:
        frame = frames.get(table)
        report.extend(
            validate_frame(table, frame if frame is not None else pd.DataFrame(), context=frames)
        )
    return report


def compute_assumption_set_hash(frames: Mapping[str, pd.DataFrame]) -> str:
    """计算假设集内容的确定性版本哈希（SHA-256）。"""
    payload = {
        "hash_version": HASH_VERSION,
        "tables": {
            table: _canonical_rows(_hash_records(frames.get(table), _table_columns(table)))
            for table in ASSUMPTION_TABLES
        },
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _hash_records(frame: pd.DataFrame | None, columns: tuple[str, ...]) -> list[dict[str, Any]]:
    if frame is None or frame.empty:
        return []
    return [{column: record.get(column) for column in columns} for record in frame.to_dict("records")]


def aop_target_from_frame(frame: pd.DataFrame | None) -> AopTarget:
    """由 ``aop_targets`` 表构造计算层 :class:`AopTarget`（指标口径与 registry 枚举一致）。"""
    values: dict[str, float] = {}
    if frame is not None and not frame.empty:
        for record in frame.to_dict("records"):
            metric = str(record.get("metric") or "").strip()
            if metric not in registry.AOP_METRICS:
                raise ValueError(f"未登记的 AOP 指标：{metric!r}")
            values[metric] = float(record.get("target_value"))
    return AopTarget(**values)


@dataclass(frozen=True)
class AssumptionGateDecision:
    """一次假设集门禁判定的完整结果（含单元格级校验报告）。"""

    project_id: str
    scenario_id: str
    assumption_set_id: str
    passed: bool
    reason_code: str
    status_code: int
    message: str
    version_hash: str
    confirmed_version_hash: str | None
    confirmed_at: str | None
    error_count: int
    warning_count: int
    report: dict[str, Any]

    @property
    def assumption_set_confirmed(self) -> bool:
        return self.passed

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "scenario_id": self.scenario_id,
            "assumption_set_id": self.assumption_set_id,
            "passed": self.passed,
            "reason_code": self.reason_code,
            "status_code": self.status_code,
            "message": self.message,
            "version_hash": self.version_hash,
            "confirmed_version_hash": self.confirmed_version_hash,
            "confirmed_at": self.confirmed_at,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "assumption_set_confirmed": self.assumption_set_confirmed,
            "report": self.report,
        }


def _message(reason: str, error_count: int) -> str:
    if reason == REASON_OK:
        return "假设集版本已确认，可用于正式运行 / 正式缺口评估"
    if reason == REASON_VALIDATION_ERROR:
        return f"假设集存在 {error_count} 项校验错误，已被阻断；请先修复出错单元格"
    if reason == REASON_NOT_CONFIRMED:
        return "假设集当前版本尚未确认，已被阻断；请先确认假设集版本"
    return "假设集在确认之后已被修改，已被阻断；请重新确认假设集版本"


def _decision(
    *,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
    reason: str,
    version_hash: str,
    confirmation: Mapping[str, Any] | None,
    report: InputValidationReport,
) -> AssumptionGateDecision:
    counts = report.counts()
    error_count = int(counts.get(registry.ERROR, 0))
    warning_count = int(counts.get(registry.WARNING, 0))
    return AssumptionGateDecision(
        project_id=project_id,
        scenario_id=scenario_id,
        assumption_set_id=assumption_set_id,
        passed=reason == REASON_OK,
        reason_code=reason,
        status_code=_STATUS_BY_REASON[reason],
        message=_message(reason, error_count),
        version_hash=version_hash,
        confirmed_version_hash=str(confirmation["version_hash"]) if confirmation else None,
        confirmed_at=str(confirmation["confirmed_at"]) if confirmation and confirmation.get("confirmed_at") else None,
        error_count=error_count,
        warning_count=warning_count,
        report=report.to_dict(),
    )


def load_assumption_frames(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
) -> dict[str, pd.DataFrame]:
    """读取假设集三张表；不存在时抛 ``KeyError``（由调用方映射为 404）。"""
    frames = load_business_assumption_set(db_url_or_path, project_id, scenario_id, assumption_set_id)
    if frames is None:
        raise KeyError(f"假设集不存在：{project_id}/{scenario_id}/{assumption_set_id}")
    return frames


def evaluate_assumption_gate(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
) -> AssumptionGateDecision:
    """判定某假设集当前版本是否允许用于正式运行 / 正式缺口评估（零绕过；不写库）。"""
    frames = load_assumption_frames(db_url_or_path, project_id, scenario_id, assumption_set_id)
    report = validate_assumption_frames(frames)
    report.log_warnings()
    version_hash = compute_assumption_set_hash(frames)
    confirmation = get_assumption_set_confirmation(
        db_url_or_path, project_id, scenario_id, assumption_set_id
    )

    if report.blocking:
        reason = REASON_VALIDATION_ERROR
    elif confirmation is None:
        reason = REASON_NOT_CONFIRMED
    elif str(confirmation.get("version_hash")) != version_hash:
        reason = REASON_DATA_CHANGED
    else:
        reason = REASON_OK
    return _decision(
        project_id=project_id,
        scenario_id=scenario_id,
        assumption_set_id=assumption_set_id,
        reason=reason,
        version_hash=version_hash,
        confirmation=confirmation,
        report=report,
    )


def confirm_assumption_set(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
) -> AssumptionGateDecision:
    """确认某假设集当前版本（存在 ``ERROR`` 时拒绝确认，不写库）。"""
    frames = load_assumption_frames(db_url_or_path, project_id, scenario_id, assumption_set_id)
    report = validate_assumption_frames(frames)
    report.log_warnings()
    version_hash = compute_assumption_set_hash(frames)

    if report.blocking:
        return _decision(
            project_id=project_id,
            scenario_id=scenario_id,
            assumption_set_id=assumption_set_id,
            reason=REASON_VALIDATION_ERROR,
            version_hash=version_hash,
            confirmation=None,
            report=report,
        )

    record = save_assumption_set_confirmation(
        db_url_or_path,
        project_id,
        scenario_id,
        assumption_set_id,
        version_hash=version_hash,
        validation_summary={"hash_version": HASH_VERSION, "counts": report.counts()},
    )
    return _decision(
        project_id=project_id,
        scenario_id=scenario_id,
        assumption_set_id=assumption_set_id,
        reason=REASON_OK,
        version_hash=version_hash,
        confirmation=record,
        report=report,
    )


__all__ = [
    "ASSUMPTION_TABLES",
    "HASH_VERSION",
    "REASON_DATA_CHANGED",
    "REASON_NOT_CONFIRMED",
    "REASON_OK",
    "REASON_VALIDATION_ERROR",
    "AssumptionGateDecision",
    "AssumptionPayloadError",
    "aop_target_from_frame",
    "compute_assumption_set_hash",
    "confirm_assumption_set",
    "evaluate_assumption_gate",
    "load_assumption_frames",
    "normalize_assumption_frames",
    "validate_assumption_frames",
]
