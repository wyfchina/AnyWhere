"""Anylo 统一校验服务（P3.1）——**只执行** ``engine/schema_registry`` 声明的规则。

职责边界（见 ``docs/p3-input-experience-handoff.md`` §2.1 / §2.2）：

- 本模块是规则的**执行者**，不得维护第二份规则定义；所有必填、枚举、范围、格式、
  主键/唯一、外键、跨字段与条件规则一律从 :mod:`engine.schema_registry` 读取。
- 发现规则缺失或不可执行时，只能提出登记请求（补进规范字段模型并走裁决流程），不得就地硬编码。
- 阻断语义：``ERROR`` 阻断保存/确认/运行；``WARNING`` 不阻断但必须展示并留痕；``INFO`` 仅提示。
- 首期主键/唯一键冲突按“整批拒绝”处理（不提供覆盖/跳过/合并）。

本模块不写库、不改数据，只产出 :class:`InputValidationReport`。
"""

from __future__ import annotations

import json
import logging
import math
import re
import zoneinfo
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Iterable, Mapping, Sequence

import pandas as pd

from engine import schema_registry as reg

logger = logging.getLogger(__name__)

_ERROR = reg.ERROR
_WARNING = reg.WARNING
_INFO = reg.INFO

#: 单表行级规则产生的问题码（字段/跨字段/条件/唯一键/未知列）。
#: 当某张表已先行完成行级校验、随后又把同一批数据交给跨表体检时，
#: 合并报告需丢弃该表的这部分问题，避免同一问题被重复计数与重复展示；
#: 外键（``E_FK_NOT_FOUND``）与遗留口径（``E_LEGACY_RULE``）属于跨表语义，必须保留。
ROW_LEVEL_CODES: tuple[str, ...] = (
    "E_REQUIRED",
    "E_TYPE",
    "E_ENUM",
    "E_RANGE",
    "E_FORMAT",
    "E_TIMEZONE",
    "E_DUPLICATE_KEY",
    "E_CROSS_FIELD",
    "E_CONDITIONAL",
    "I_UNKNOWN_FIELD",
)


# ---------------------------------------------------------------------------
# 报告结构
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ValidationIssue:
    """单条结构化校验结果。"""

    table: str
    row_id: str | None
    field: str | None
    severity: str
    code: str
    message: str
    hint: str = ""
    row_index: int | None = None  # 0 基行号，供前端定位单元格（提交顺序）

    def to_dict(self) -> dict[str, Any]:
        return {
            "table": self.table,
            "row_id": self.row_id,
            "field": self.field,
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "hint": self.hint,
            "row_index": self.row_index,
        }

    def to_message(self) -> str:
        parts = [self.table]
        if self.row_id:
            parts.append(self.row_id)
        if self.field:
            parts.append(self.field)
        return f"{' '.join(parts)}：{self.message}"


@dataclass
class InputValidationReport:
    """统一校验报告（稳定错误码 + 表/行/字段定位 + 严重级别）。"""

    issues: list[ValidationIssue] = field(default_factory=list)
    #: ``coerce_rows`` 场景下：规范化数据框行号 -> 提交顺序行号（0 基）；
    #: 用于把后续针对数据框的校验结果映射回用户提交的原始行，供前端定位单元格。
    row_index_map: list[int] | None = None

    def add(
        self,
        *,
        table: str,
        severity: str,
        code: str,
        message: str,
        row_id: str | None = None,
        field_name: str | None = None,
        hint: str = "",
        row_index: int | None = None,
    ) -> None:
        self.issues.append(
            ValidationIssue(
                table=table,
                row_id=row_id,
                field=field_name,
                severity=severity,
                code=code,
                message=message,
                hint=hint,
                row_index=row_index,
            )
        )

    def extend(self, other: "InputValidationReport | Iterable[ValidationIssue]") -> None:
        if isinstance(other, InputValidationReport):
            self.issues.extend(other.issues)
        else:
            self.issues.extend(other)

    def by_severity(self, severity: str) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == severity]

    @property
    def errors(self) -> list[ValidationIssue]:
        return self.by_severity(_ERROR)

    @property
    def warnings(self) -> list[ValidationIssue]:
        return self.by_severity(_WARNING)

    @property
    def infos(self) -> list[ValidationIssue]:
        return self.by_severity(_INFO)

    @property
    def blocking(self) -> bool:
        """是否存在阻断性问题（任一 ``ERROR``）。"""
        return any(i.severity == _ERROR for i in self.issues)

    def counts(self) -> dict[str, int]:
        return {
            _ERROR: len(self.errors),
            _WARNING: len(self.warnings),
            _INFO: len(self.infos),
        }

    def messages(self, severity: str | None = None) -> list[str]:
        src = self.issues if severity is None else self.by_severity(severity)
        return [i.to_message() for i in src]

    def error_messages(self) -> list[str]:
        """兼容既有接口的字符串错误列表（仅 ``ERROR``）。"""
        return self.messages(_ERROR)

    def warning_messages(self) -> list[str]:
        return self.messages(_WARNING)

    def to_dict(self) -> dict[str, Any]:
        return {
            "issues": [i.to_dict() for i in self.issues],
            "counts": self.counts(),
            "blocking": self.blocking,
        }

    def log_warnings(self) -> None:
        """WARNING 留痕：写入应用日志（持久化审计随确认版本在 P3.3 落地）。"""
        for issue in self.warnings:
            logger.warning(
                "输入校验警告 table=%s row=%s field=%s code=%s message=%s",
                issue.table,
                issue.row_id,
                issue.field,
                issue.code,
                issue.message,
            )


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, float) and math.isnan(value):
        return True
    try:
        na = pd.isna(value)
    except (TypeError, ValueError):
        return False
    return bool(na) if isinstance(na, bool) else False


def _parse_datetime(value: Any) -> datetime | None:
    """解析日期时间；无法解析返回 None（不抛异常）。"""
    if isinstance(value, datetime):
        return value
    if isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.to_pydatetime()
    text = str(value).strip()
    if not text:
        return None
    try:
        ts = pd.to_datetime(text, errors="coerce")
    except (ValueError, TypeError):
        return None
    if ts is None or pd.isna(ts):
        return None
    return ts.to_pydatetime() if isinstance(ts, pd.Timestamp) else None


def _to_comparable(dt: datetime) -> datetime:
    """统一时区，避免 aware/naive 混用比较报错。"""
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _row_id(rule: reg.TableRule, values: Mapping[str, Any], row_index: int) -> str:
    parts: list[str] = []
    for key in rule.key_fields:
        val = values.get(key)
        if _is_empty(val):
            parts = []
            break
        parts.append(f"{key}={val}")
    return " ".join(parts) if parts else f"#{row_index + 1}"


def _code_spec(code: str) -> reg.ErrorCodeSpec:
    return reg.ERROR_CODES.get(code, reg.ErrorCodeSpec(code, _ERROR, code))


# ---------------------------------------------------------------------------
# 声明式校验器执行器
# ---------------------------------------------------------------------------
# 规则**定义**在规范字段模型（``FieldRule.validator``），本模块只负责**执行**：
# 这里维护的是"校验器标识 -> 执行函数"的实现表，不承载任何业务阈值或取值范围。
@lru_cache(maxsize=1)
def _iana_timezones() -> frozenset[str]:
    """本机 IANA 时区库（``tzdata``）中的全部时区标识；只加载一次。"""
    try:
        return frozenset(zoneinfo.available_timezones())
    except zoneinfo.ZoneInfoNotFoundError as exc:  # pragma: no cover - 依赖缺失
        raise RuntimeError(
            "无法加载 IANA 时区库，无法执行 timezone 校验：请先安装 tzdata（pip install tzdata）"
        ) from exc


def _exec_iana_timezone(value: str) -> tuple[str, str] | None:
    if value in _iana_timezones():
        return None
    return (
        "E_TIMEZONE",
        f"时区（timezone）取值 {value!r} 不是有效的 IANA 时区标识（需形如 Asia/Shanghai、UTC，区分大小写）",
    )


#: 校验器标识 -> 执行函数；执行函数返回 ``(稳定错误码, 消息)``，通过时返回 ``None``。
_VALIDATORS = {
    "iana_timezone": _exec_iana_timezone,
}


def _assert_declared_validators_implemented() -> None:
    """规范字段模型声明的校验器必须都有实现；缺失时在导入期失败，避免规则被静默跳过。"""
    missing = [
        f"{table.name}.{f.name}={f.validator!r}"
        for table in reg.TABLES.values()
        for f in table.fields
        if f.validator and f.validator not in _VALIDATORS
    ]
    if missing:
        raise NotImplementedError("规范字段模型声明了未实现的校验器：" + ", ".join(missing))


_assert_declared_validators_implemented()


# ---------------------------------------------------------------------------
# 单条记录校验（字段级 + 跨字段 + 条件）
# ---------------------------------------------------------------------------
def _validate_record(
    rule: reg.TableRule,
    record: Mapping[str, Any],
    *,
    table_name: str,
    row_index: int,
    row_id: str | None = None,
    report: InputValidationReport | None = None,
    apply_defaults: bool = False,
) -> tuple[dict[str, Any], list[ValidationIssue]]:
    """校验并规范化单条记录；返回（规范化值, 本行问题列表）。"""
    issues: list[ValidationIssue] = []
    values: dict[str, Any] = {}

    def add(field_name: str | None, code: str, message: str, severity: str, hint: str = "") -> None:
        spec = _code_spec(code)
        issues.append(
            ValidationIssue(
                table=table_name,
                row_id=row_id,
                field=field_name,
                severity=severity,
                code=code,
                message=message,
                hint=hint or spec.hint,
                row_index=row_index,
            )
        )

    for f in rule.fields:
        raw = record.get(f.name)
        if _is_empty(raw):
            if f.required:
                add(f.name, "E_REQUIRED", f"{f.display_name}（{f.name}）为必填字段", f.severity, _code_spec("E_REQUIRED").hint)
                continue
            values[f.name] = f.default if (apply_defaults and f.has_default) else None
            continue

        if isinstance(raw, str):
            raw = raw.strip()

        dtype = f.dtype
        if dtype == "string":
            values[f.name] = str(raw)
        elif dtype in ("int", "float"):
            try:
                num = float(raw)
                if math.isnan(num) or math.isinf(num):
                    raise ValueError("nan/inf")
            except (TypeError, ValueError):
                add(
                    f.name,
                    "E_TYPE",
                    f"{f.display_name}（{f.name}）必须为{'整数' if dtype == 'int' else '有效数字'}，实际为 {raw!r}",
                    f.severity,
                )
                continue
            if dtype == "int":
                if not float(num).is_integer():
                    add(f.name, "E_TYPE", f"{f.display_name}（{f.name}）必须为整数，实际为 {raw!r}", f.severity)
                    continue
                values[f.name] = int(num)
            else:
                values[f.name] = num
        elif dtype == "bool":
            if isinstance(raw, bool):
                values[f.name] = raw
            elif isinstance(raw, (int, float)) and float(raw) in (0.0, 1.0):
                values[f.name] = bool(raw)
            else:
                text = str(raw).strip().lower()
                if text in ("true", "false"):
                    values[f.name] = text == "true"
                else:
                    add(
                        f.name,
                        "E_TYPE",
                        f"{f.display_name}（{f.name}）必须是布尔值（true / false），实际为 {raw!r}",
                        f.severity,
                    )
                    continue
        elif dtype == "datetime":
            if _parse_datetime(raw) is None:
                add(
                    f.name,
                    "E_FORMAT",
                    f"{f.display_name}（{f.name}）必须是可解析的日期时间（ISO-8601），实际为 {raw!r}",
                    f.severity,
                )
                continue
            values[f.name] = raw if isinstance(raw, str) else str(raw)
        elif dtype == "json":
            text = str(raw)
            try:
                json.loads(text)
            except (TypeError, ValueError):
                add(f.name, "E_FORMAT", f"{f.display_name}（{f.name}）必须是合法 JSON", f.severity)
                continue
            values[f.name] = text
        elif dtype in ("number_map", "object_list"):
            # 结构化字段（映射/对象列表）由 validate_scenario_overlay 单独执行
            values[f.name] = raw
            continue
        else:
            add(f.name, "E_TYPE", f"{f.display_name}（{f.name}）不支持表格录入（类型 {dtype}）", f.severity)
            continue

        value = values[f.name]

        if f.enum is not None and str(value) not in f.enum:
            add(
                f.name,
                "E_ENUM",
                f"{f.display_name}（{f.name}）取值 {value!r} 不在允许范围内：{' / '.join(f.enum)}",
                f.severity,
            )

        if dtype in ("int", "float"):
            num_val = float(value)
            bounds = []
            if f.ge is not None and num_val < f.ge:
                bounds.append(f">= {f.ge}")
            if f.gt is not None and num_val <= f.gt:
                bounds.append(f"> {f.gt}")
            if f.le is not None and num_val > f.le:
                bounds.append(f"<= {f.le}")
            if f.lt is not None and num_val >= f.lt:
                bounds.append(f"< {f.lt}")
            if bounds:
                add(
                    f.name,
                    "E_RANGE",
                    f"{f.display_name}（{f.name}）取值 {num_val} 超出允许范围（需 {' 且 '.join(bounds)}）",
                    f.severity,
                )

        if f.pattern and isinstance(value, str) and not re.fullmatch(f.pattern, value):
            add(
                f.name,
                "E_FORMAT",
                f"{f.display_name}（{f.name}）格式不符：{f.pattern_hint or f.pattern}，实际为 {value!r}",
                f.severity,
            )

        if f.validator and isinstance(value, str):
            executor = _VALIDATORS.get(f.validator)
            if executor is not None:
                result = executor(value)
                if result is not None:
                    code, message = result
                    add(f.name, code, message, f.severity, _code_spec(code).hint)

    # 跨字段规则
    for cfr in rule.cross_field_rules:
        left = values.get(cfr.left)
        right = values.get(cfr.right)
        if _is_empty(left) or _is_empty(right):
            continue
        ok: bool
        try:
            if isinstance(left, str) or isinstance(right, str):
                ldt, rdt = _parse_datetime(left), _parse_datetime(right)
                if ldt is None or rdt is None:
                    continue
                ok = _to_comparable(ldt) >= _to_comparable(rdt)
            else:
                ok = float(left) >= float(right)
        except (TypeError, ValueError):
            continue
        if not ok:
            add(cfr.left, cfr.code, f"{cfr.message}（{cfr.left}={left!r}, {cfr.right}={right!r}）", cfr.severity, cfr.hint)

    # 条件规则
    for cr in rule.conditional_rules:
        when_val = values.get(cr.when_field)
        if _is_empty(when_val) or str(when_val) != str(cr.when_equals):
            continue
        then_val = values.get(cr.then_field)
        if cr.then_in is not None:
            # 4.2-3：取值集合约束（空值不判定，由必填规则处理）
            if _is_empty(then_val):
                continue
            if str(then_val) not in {str(item) for item in cr.then_in}:
                add(
                    cr.then_field,
                    cr.code,
                    f"{cr.message}（{cr.then_field}={then_val!r}）",
                    cr.severity,
                    cr.hint,
                )
            continue
        if _is_empty(then_val):
            continue
        try:
            num_then = float(then_val)
        except (TypeError, ValueError):
            continue
        violated = (
            (cr.then_gt is not None and num_then <= cr.then_gt)
            or (cr.then_ge is not None and num_then < cr.then_ge)
            or (cr.then_le is not None and num_then > cr.then_le)
            or (cr.then_lt is not None and num_then >= cr.then_lt)
        )
        if violated:
            add(cr.then_field, cr.code, f"{cr.message}（{cr.then_field}={num_then}）", cr.severity, cr.hint)

    if report is not None:
        report.extend(issues)
    return values, issues


# ---------------------------------------------------------------------------
# 对外接口：表格行（录入 / 粘贴 / Excel 导入）
# ---------------------------------------------------------------------------
def coerce_rows(
    table_name: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    apply_defaults: bool = False,
) -> tuple[pd.DataFrame, InputValidationReport]:
    """按规范字段模型校验并规范化提交行。

    - 含 ``ERROR`` 的行不进入返回的 DataFrame（整批拒绝由调用方依据 ``report.blocking`` 决定）。
    - 报告中的 ``row_index`` 为提交顺序的 0 基行号，供前端定位单元格。
    - ``apply_defaults=True`` 时，可空字段留空将回填规范字段模型声明的默认值
      （用于主键含可空字段的表，如 ``production_shift_tiers`` 的 ``period_id`` 默认行）。
    """
    rule = reg.get_table(table_name)
    report = InputValidationReport()
    known = {f.name for f in rule.fields}
    cleaned: list[dict[str, Any]] = []
    all_values: list[dict[str, Any]] = []
    kept_indexes: list[int] = []
    unknown_columns: set[str] = set()

    for row_index, raw_row in enumerate(rows):
        record = dict(raw_row) if isinstance(raw_row, Mapping) else {}
        unknown_columns.update(str(c) for c in set(record) - known)
        row_id = _row_id(rule, record, row_index)
        values, row_issues = _validate_record(
            rule,
            record,
            table_name=table_name,
            row_index=row_index,
            row_id=row_id,
            apply_defaults=apply_defaults,
        )
        report.extend(row_issues)
        all_values.append(values)
        if any(i.severity == _ERROR for i in row_issues):
            continue
        cleaned.append(values)
        kept_indexes.append(row_index)

    for col in sorted(unknown_columns):
        report.add(
            table=table_name,
            row_id=None,
            field_name=col,
            severity=_INFO,
            code="I_UNKNOWN_FIELD",
            message=f"字段 {col} 未在规范字段模型中登记，已忽略",
            hint=_code_spec("I_UNKNOWN_FIELD").hint,
        )

    _check_duplicate_keys(rule, all_values, table_name=table_name, report=report)

    columns = [f.name for f in rule.fields]
    df = pd.DataFrame(cleaned, columns=columns)
    report.row_index_map = kept_indexes
    return df, report


def rebase_table_issues(
    report: InputValidationReport,
    *,
    table_name: str,
    row_index_map: Sequence[int] | None = None,
    drop_codes: Sequence[str] = (),
) -> InputValidationReport:
    """把针对规范化数据框的报告整理为面向“提交行”的报告（仅作用于指定表）。

    - ``drop_codes``：丢弃该表中已由行级校验报告过的问题码，避免重复计数；
    - ``row_index_map``：把数据框行号映射回提交顺序行号（0 基）；缺失或越界时保留原值。

    本函数只做行号与去重整理，不改变任何规则判定结果。
    """
    dropped = set(drop_codes)
    out = InputValidationReport()
    for issue in report.issues:
        if issue.table == table_name:
            if issue.code in dropped:
                continue
            if (
                row_index_map is not None
                and issue.row_index is not None
                and 0 <= issue.row_index < len(row_index_map)
            ):
                issue = replace(issue, row_index=row_index_map[issue.row_index])
        out.issues.append(issue)
    return out


def _check_duplicate_keys(
    rule: reg.TableRule,
    records: Sequence[Mapping[str, Any]],
    *,
    table_name: str,
    report: InputValidationReport,
) -> None:
    if not rule.key_fields:
        return
    seen: dict[tuple[Any, ...], int] = {}
    for idx, rec in enumerate(records):
        key = tuple(rec.get(k) for k in rule.key_fields)
        if any(_is_empty(v) for v in key):
            continue
        first = seen.get(key)
        if first is None:
            seen[key] = idx
            continue
        key_text = " ".join(f"{k}={v}" for k, v in zip(rule.key_fields, key))
        report.add(
            table=table_name,
            row_id=key_text,
            field_name=rule.key_fields[0],
            severity=_ERROR,
            code="E_DUPLICATE_KEY",
            message=f"主键/唯一键重复（{' + '.join(rule.key_fields)}），与第 {first + 1} 行冲突；首期整批拒绝，不提供覆盖/跳过/合并",
            hint=_code_spec("E_DUPLICATE_KEY").hint,
            row_index=idx,
        )


# ---------------------------------------------------------------------------
# 对外接口：已入库 / 已加载的数据框（工程库、案例包）
# ---------------------------------------------------------------------------
def validate_frame(
    table_name: str,
    df: pd.DataFrame,
    *,
    context: Mapping[str, pd.DataFrame] | None = None,
) -> InputValidationReport:
    """对已加载的数据框执行规范字段模型规则（含主键、跨字段、条件与外键）。"""
    rule = reg.get_table(table_name)
    report = InputValidationReport()
    records = df.to_dict("records") if not df.empty else []
    for row_index, record in enumerate(records):
        row_id = _row_id(rule, record, row_index)
        _validate_record(rule, record, table_name=table_name, row_index=row_index, row_id=row_id, report=report)

    _check_duplicate_keys(rule, records, table_name=table_name, report=report)

    if context:
        _check_foreign_keys(rule, records, table_name=table_name, context=context, report=report)
    return report


def _check_foreign_keys(
    rule: reg.TableRule,
    records: Sequence[Mapping[str, Any]],
    *,
    table_name: str,
    context: Mapping[str, pd.DataFrame],
    report: InputValidationReport,
) -> None:
    for f in rule.fields:
        if not f.references:
            continue
        target_table, _, target_field = f.references.partition(".")
        target_df = context.get(target_table)
        if target_df is None or target_field not in getattr(target_df, "columns", []):
            continue
        known = {str(v).strip() for v in target_df[target_field].tolist() if not _is_empty(v)}
        for row_index, rec in enumerate(records):
            value = rec.get(f.name)
            if _is_empty(value):
                continue
            if str(value).strip() in known:
                continue
            report.add(
                table=table_name,
                row_id=_row_id(rule, rec, row_index),
                field_name=f.name,
                severity=f.severity,
                code="E_FK_NOT_FOUND",
                message=f"{f.display_name}（{f.name}）取值 {value!r} 在 {f.references} 中不存在",
                hint=_code_spec("E_FK_NOT_FOUND").hint,
                row_index=row_index,
            )


def validate_bundle(frames: Mapping[str, pd.DataFrame]) -> InputValidationReport:
    """对一组已加载表执行规范字段模型规则（仅首期已批准且在 ``frames`` 中存在的表）。"""
    report = InputValidationReport()
    for name in reg.APPROVED_TABLE_NAMES:
        df = frames.get(name)
        if df is None:
            continue
        report.extend(validate_frame(name, df, context=frames))
    return report


# ---------------------------------------------------------------------------
# 对外接口：情景参数对象（ScenarioOverlay）
# ---------------------------------------------------------------------------
def _overlay_field_rule(rule: reg.TableRule, name: str) -> reg.FieldRule | None:
    for f in rule.fields:
        if f.name == name:
            return f
    return None


def _loader_error_code(err_type: str) -> str:
    """把 Pydantic 加载契约的错误类型映射到规范字段模型已登记的稳定错误码。"""
    if err_type in {"missing", "string_too_short"}:
        return "E_REQUIRED"
    if err_type.startswith(("greater_than", "less_than", "multiple_of")):
        return "E_RANGE"
    if err_type in {"enum", "literal_error"}:
        return "E_ENUM"
    return "E_TYPE"


def _loader_contract_issues(
    payload: Any,
    *,
    rule: reg.TableRule,
    row_id: str,
    report: InputValidationReport,
) -> None:
    """用派生自规范字段模型的 Pydantic 契约复核结构/类型口径（评审 P1-02）。

    规则**定义**仍只在规范字段模型；``engine/scenario_loader`` 的 Pydantic 模型是映射载体，
    本步骤不新增任何业务规则，只保证“统一校验不阻断 ⇔ 情景可被加载”：

    - 统一校验原先把显式 ``null``、空字符串、非对象列表元素、非字符串映射键等一律当作
      “空值跳过”，而加载器会拒绝这些输入，于是出现“校验通过、运行时报错”；
    - 这里把加载器拒绝的输入同样登记为 ``ERROR``，并按规范字段模型的口径定位到
      ``(table, row_id, field)``；
    - 若规范字段模型规则已就同一 ``(table, row_id, field)`` 产出 ``ERROR``，则不再重复计数。
    """
    from pydantic import ValidationError

    # 延迟导入：engine.contracts 依赖本模块，engine.scenario_loader 又依赖 engine.contracts
    from engine.scenario_loader import ScenarioOverlay

    try:
        ScenarioOverlay.model_validate(payload)
    except ValidationError as exc:
        errors = exc.errors()
    else:
        return

    covered = {(i.table, i.row_id, i.field) for i in report.errors}
    for err in errors:
        loc = tuple(str(part) for part in err.get("loc", ()))
        top = loc[0] if loc else ""
        field_rule = _overlay_field_rule(rule, top)
        code = _loader_error_code(str(err.get("type", "")))

        table = rule.name
        rid = row_id
        row_index = 0
        field_name: str | None = ".".join(loc) if loc else None
        if field_rule is not None and field_rule.dtype == "object_list" and len(loc) >= 3:
            item_rule = reg.get_table(field_rule.item_table) if field_rule.item_table else None
            if item_rule is not None:
                table = item_rule.name
                rid = f"{top}[{loc[1]}]"
                row_index = int(loc[1]) if loc[1].isdigit() else 0
                field_name = ".".join(loc[2:])
        elif field_rule is not None and field_rule.dtype == "number_map" and len(loc) >= 2:
            rid = f"{row_id} {top}[{loc[1]}]"
            field_name = top

        if (table, rid, field_name) in covered:
            continue  # 规范字段模型规则已覆盖同一问题，避免重复计数

        report.add(
            table=table,
            row_id=rid,
            field_name=field_name,
            severity=_ERROR,
            code=code,
            message=(
                f"{field_name or rule.display_name} 不符合情景参数加载契约："
                f"{err.get('msg', '')}（{err.get('type', '')}）；"
                "统一校验与情景加载口径必须一致，显式空值/空字符串不会被静默接受"
            ),
            hint=_code_spec(code).hint,
            row_index=row_index,
        )


def validate_scenario_overlay(payload: Mapping[str, Any]) -> InputValidationReport:
    """校验情景参数对象及其嵌套列表项（规则全部来自规范字段模型）。

    末尾追加一次**加载契约一致性复核**（见 :func:`_loader_contract_issues`）：
    统一校验不得出现“校验通过但 ``ScenarioOverlay`` 无法加载”的口径缺口。
    """
    rule = reg.get_table("scenario_overlay")
    report = InputValidationReport()
    record = dict(payload) if isinstance(payload, Mapping) else {}
    row_id = str(record.get("scenario_id") or "(未命名情景)")

    values, _ = _validate_record(
        rule,
        record,
        table_name=rule.name,
        row_index=0,
        row_id=row_id,
        report=report,
        apply_defaults=True,
    )

    # number_map / object_list 需要在标量规则之外单独执行
    for f in rule.fields:
        raw = record.get(f.name)
        if f.dtype == "number_map":
            if raw is None:
                continue
            if not isinstance(raw, Mapping):
                report.add(
                    table=rule.name,
                    row_id=row_id,
                    field_name=f.name,
                    severity=f.severity,
                    code="E_TYPE",
                    message=f"{f.display_name}（{f.name}）必须为键值映射",
                    row_index=0,
                )
                continue
            for key, val in raw.items():
                if _is_empty(val):
                    continue
                try:
                    num = float(val)
                    if math.isnan(num) or math.isinf(num):
                        raise ValueError("nan/inf")
                except (TypeError, ValueError):
                    report.add(
                        table=rule.name,
                        row_id=f"{row_id} {f.name}[{key}]",
                        field_name=f.name,
                        severity=f.severity,
                        code="E_TYPE",
                        message=f"{f.display_name}（{f.name}）键 {key!r} 的取值必须为数字，实际为 {val!r}",
                        row_index=0,
                    )
        elif f.dtype == "object_list":
            if raw is None:
                continue
            if not isinstance(raw, (list, tuple)):
                report.add(
                    table=rule.name,
                    row_id=row_id,
                    field_name=f.name,
                    severity=f.severity,
                    code="E_TYPE",
                    message=f"{f.display_name}（{f.name}）必须为列表",
                    row_index=0,
                )
                continue
            item_rule = reg.get_table(f.item_table) if f.item_table else None
            if item_rule is None:
                report.add(
                    table=rule.name,
                    row_id=row_id,
                    field_name=f.name,
                    severity=_ERROR,
                    code="E_LEGACY_RULE",
                    message=f"{f.name} 未登记元素规则表，无法执行校验（请提交规则登记请求）",
                    row_index=0,
                )
                continue
            for idx, item in enumerate(raw):
                item_record = dict(item) if isinstance(item, Mapping) else {}
                _validate_record(
                    item_rule,
                    item_record,
                    table_name=item_rule.name,
                    row_index=idx,
                    row_id=f"{f.name}[{idx}]",
                    report=report,
                    apply_defaults=True,
                )
    # 加载契约一致性复核：统一校验不阻断 ⇔ ScenarioOverlay 可加载（评审 P1-02）
    _loader_contract_issues(payload, rule=rule, row_id=row_id, report=report)
    _ = values
    return report


def validate_value(table_name: str, field_name: str, value: Any) -> list[ValidationIssue]:
    """执行单个字段的规范字段模型规则（供 Pydantic 契约映射层复用）。

    Pydantic 模型借此引用 registry 的规则（如 ``open_hours_json`` 必须为合法 JSON），
    避免在契约模型里维护第二份规则定义；本函数不新增规则，只执行 registry 声明。
    """
    rule = reg.TABLES.get(table_name)
    if rule is None:
        return []
    if rule.field_map().get(field_name) is None:
        return []
    _, issues = _validate_record(
        rule,
        {field_name: value},
        table_name=table_name,
        row_index=0,
        row_id=None,
    )
    return [i for i in issues if i.field == field_name]


__all__ = [
    "ValidationIssue",
    "InputValidationReport",
    "coerce_rows",
    "rebase_table_issues",
    "validate_frame",
    "validate_bundle",
    "validate_scenario_overlay",
    "validate_value",
]
