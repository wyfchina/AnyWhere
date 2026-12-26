"""Phase 4 / 4.2-3：商业假设台账 → overlay / config 确定性编译器（零 DB、零求解）。

口径（``docs/no-first-phase4-design.md`` ADR-P4-01 / ADR-P4-03 / ADR-P4-07）：

- **纯函数**：输入已按 ``engine/schema_registry.py`` 校验的假设集五张表数据框，输出
  (a) 供 ``engine.headless.inputs.apply_variant_overlay`` 消费的变体字典、
  (b) 供 ``NoRunConfig`` 消费的配置覆盖（``wacc_annual_rate`` / ``objective_mode``）、
  (c) 结构化 ``applied_assumptions`` 留痕清单；不读库、不求解、不写任何帧；
- **类型 ↔ 作用域配对唯一来源**是 ``registry.ASSUMPTION_TYPE_SCOPES``（registry 同时据此生成
  条件规则）；本模块只做复核与编译，不写第二份规则；
- **冲突与非法值一律 fail-closed**：同一（类型, 作用域, 目标）重复且取值不同、同一站点两条
  互相矛盾的三态、运行口径参数多行、全局 WACC 两个不同值等，直接抛
  :class:`AssumptionCompileError`，**绝不按顺序静默覆盖**；
- **零变更恒等**：空明细、或全部条目等于默认值（乘子 ``1.0`` / WACC ``0.0`` /
  目标模式 ``MIN_COST``）时，不产生任何覆盖键，基线输入与配置指纹逐字节不变
  （显式等于默认值的条目仍记入 ``applied_assumptions``，``effect = "IDENTITY"``）。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

from engine import schema_registry as registry

#: 明细表 / 站点取舍表 / 运行口径参数表（与 registry.BUSINESS_ASSUMPTION_TABLE_NAMES 一致）
DETAIL_TABLE = "business_assumptions"
SITE_STATE_TABLE = "business_assumption_site_states"
RUN_PARAM_TABLE = "business_assumption_run_params"

#: 编译失败原因码（调用方映射为 422；两者都不提供任何绕过开关）
REASON_CONFLICT = "ASSUMPTION_CONFLICT"
REASON_INVALID = "ASSUMPTION_INVALID"

#: 请求 / 结果中的假设集留痕块字段（``engine/headless/jobs.py`` 按此白名单落 result.json）
ASSUMPTION_BLOCK_FIELDS: tuple[str, ...] = (
    "assumption_set_id",
    "assumption_version_hash",
    "assumption_set_confirmed",
    "applied_assumptions",
    "merge_conflicts",
)

#: 站点三态假设的留痕类型名（明细表不承载该类型）
SITE_STATE_ASSUMPTION_TYPE = "CANDIDATE_SITE_STATE"
WACC_ASSUMPTION_TYPE = "WACC_ANNUAL_RATE"
OBJECTIVE_ASSUMPTION_TYPE = "OBJECTIVE_MODE"

#: ``NoRunConfig`` 默认值（与 ``engine.no.contracts.NoRunConfig`` 一致；等于默认值即零变更）
DEFAULT_OBJECTIVE_MODE = "MIN_COST"
DEFAULT_WACC_ANNUAL_RATE = 0.0


class AssumptionCompileError(ValueError):
    """台账编译失败（冲突 / 非法值）；``code`` 区分冲突与非法。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)

    def to_dict(self) -> dict[str, Any]:
        return {"error": "ASSUMPTION_COMPILE_ERROR", "reason_code": self.code, "message": self.message}


@dataclass(frozen=True)
class AssumptionCompilation:
    """一次确定性编译的完整产物。"""

    variant: dict[str, Any]
    config: dict[str, Any]
    applied_assumptions: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "variant": {key: _plain(value) for key, value in self.variant.items()},
            "config": {key: _plain(value) for key, value in self.config.items()},
            "applied_assumptions": [dict(item) for item in self.applied_assumptions],
        }


@dataclass(frozen=True)
class AssumptionMerge:
    """台账底座与变体 / 请求配置合并后的产物（含逐条冲突留痕）。"""

    variant: dict[str, Any]
    config: dict[str, Any]
    merge_conflicts: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "variant": {key: _plain(value) for key, value in self.variant.items()},
            "config": {key: _plain(value) for key, value in self.config.items()},
            "merge_conflicts": [dict(item) for item in self.merge_conflicts],
        }


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------


def _plain(value: Any) -> Any:
    """把 numpy / pandas 标量还原为原生类型（保证 JSON 可序列化、比较稳定）。"""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            return value.item()
        except (AttributeError, ValueError):  # pragma: no cover - 防御
            return value
    return value


def _empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _records(frames: Mapping[str, pd.DataFrame], table: str) -> list[dict[str, Any]]:
    frame = frames.get(table)
    if frame is None or not isinstance(frame, pd.DataFrame) or frame.empty:
        return []
    return [dict(record) for record in frame.to_dict("records")]


def _text(value: Any, *, label: str) -> str:
    if _empty(value):
        raise AssumptionCompileError(REASON_INVALID, f"{label} 不能为空")
    return str(value).strip()


def _multiplier(value: Any, *, label: str) -> float:
    if isinstance(value, bool) or _empty(value):
        raise AssumptionCompileError(REASON_INVALID, f"{label} 必须是有限正数：{value!r}")
    try:
        factor = float(value)
    except (TypeError, ValueError) as exc:
        raise AssumptionCompileError(REASON_INVALID, f"{label} 必须是有限正数：{value!r}") from exc
    if not math.isfinite(factor) or factor <= 0:
        raise AssumptionCompileError(REASON_INVALID, f"{label} 必须是有限正数：{value!r}")
    return factor


def _bool(value: Any, *, label: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and float(value) in (0.0, 1.0):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "false"):
        return text == "true"
    raise AssumptionCompileError(REASON_INVALID, f"{label} 必须是布尔值：{value!r}")


def _note(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "note": None if _empty(record.get("note")) else str(record.get("note")),
        "source": None if _empty(record.get("source")) else str(record.get("source")),
    }


# ---------------------------------------------------------------------------
# 编译器
# ---------------------------------------------------------------------------


def compile_assumption_frames(frames: Mapping[str, pd.DataFrame]) -> AssumptionCompilation:
    """把已校验的假设集五张表确定性地编译为 ``(variant, config, applied_assumptions)``。

    冲突与非法值一律 fail-closed（抛 :class:`AssumptionCompileError`）；零变更条目不产生覆盖键。
    """
    if not isinstance(frames, Mapping):
        raise AssumptionCompileError(REASON_INVALID, "假设集表集合必须是映射（表名 → 数据框）")

    variant: dict[str, Any] = {}
    config: dict[str, Any] = {}
    applied: list[dict[str, Any]] = []

    _compile_details(frames, variant, applied)
    _compile_site_states(frames, variant, applied)
    _compile_run_params(frames, config, applied)

    applied.sort(
        key=lambda item: (
            str(item["source_table"]),
            str(item["assumption_type"]),
            str(item["scope"]),
            str(item["target_id"]),
            str(item["field"]),
        )
    )
    return AssumptionCompilation(
        variant=variant,
        config=config,
        applied_assumptions=tuple(applied),
    )


def _compile_details(
    frames: Mapping[str, pd.DataFrame],
    variant: dict[str, Any],
    applied: list[dict[str, Any]],
) -> None:
    seen: dict[tuple[str, str, str], float] = {}
    for index, record in enumerate(_records(frames, DETAIL_TABLE)):
        label = f"{DETAIL_TABLE}[{index}]"
        assumption_type = _text(record.get("assumption_type"), label=f"{label}.assumption_type")
        scope = _text(record.get("scope"), label=f"{label}.scope")
        target_id = _text(record.get("target_id"), label=f"{label}.target_id")
        allowed = registry.ASSUMPTION_TYPE_SCOPES.get(assumption_type)
        if allowed is None:
            raise AssumptionCompileError(
                REASON_INVALID,
                f"{label} 的假设类型 {assumption_type!r} 未在 registry.ASSUMPTION_TYPE_SCOPES 登记",
            )
        if scope not in allowed:
            raise AssumptionCompileError(
                REASON_INVALID,
                f"{label} 的作用域 {scope!r} 与类型 {assumption_type!r} 不匹配"
                f"（允许 {' / '.join(allowed)}）",
            )
        if scope == "GLOBAL" and target_id != "*":
            raise AssumptionCompileError(
                REASON_INVALID, f"{label} 为 GLOBAL 作用域，target_id 必须是 *，实际 {target_id!r}"
            )
        if scope != "GLOBAL" and target_id == "*":
            raise AssumptionCompileError(
                REASON_INVALID, f"{label} 为 {scope} 作用域，target_id 不得为 *"
            )

        factor = _multiplier(record.get("multiplier"), label=f"{label}.multiplier")
        key = (assumption_type, scope, target_id)
        if key in seen:
            if seen[key] != factor:
                raise AssumptionCompileError(
                    REASON_CONFLICT,
                    f"{label} 与同假设集内另一条 {assumption_type}/{scope}/{target_id} 取值矛盾"
                    f"（{seen[key]} vs {factor}），不按顺序覆盖",
                )
            raise AssumptionCompileError(
                REASON_CONFLICT,
                f"{label} 与同假设集内另一条 {assumption_type}/{scope}/{target_id} 重复登记",
            )
        seen[key] = factor

        if assumption_type == "DEMAND_CHANGE" and scope == "BY_PERIOD":
            if not target_id.isdigit():
                raise AssumptionCompileError(
                    REASON_INVALID, f"{label} 的 BY_PERIOD 目标必须是 0 基期序整数，实际 {target_id!r}"
                )
            field = "period_demand_multipliers"
            slot: dict[str, Any] = variant.setdefault(field, {})
            if factor != 1.0:
                slot[str(int(target_id))] = factor
        elif assumption_type == "RAW_MATERIAL_PRICE" and scope == "GLOBAL":
            field = "raw_material_price_multiplier"
            if factor != 1.0:
                variant[field] = factor
        elif assumption_type == "RAW_MATERIAL_PRICE" and scope == "BY_RAW_SKU":
            field = "raw_material_price_multipliers"
            slot = variant.setdefault(field, {})
            if factor != 1.0:
                slot[target_id] = factor
        elif assumption_type == "DEMAND_CHANGE" and scope == "GLOBAL":
            field = "demand_multiplier"
            if factor != 1.0:
                variant[field] = factor
        elif assumption_type == "TARIFF_RATE" and scope == "GLOBAL":
            field = "tariff_multiplier"
            if factor != 1.0:
                variant[field] = factor
        else:  # pragma: no cover - 类型 ↔ 作用域配对已在上方复核，此处为兜底
            raise AssumptionCompileError(
                REASON_INVALID,
                f"{label} 的（类型, 作用域）组合 {assumption_type}/{scope} 没有已登记的编译通道",
            )

        applied.append(
            {
                "source_table": DETAIL_TABLE,
                "assumption_type": assumption_type,
                "scope": scope,
                "target_id": target_id,
                "field": field,
                "channel": "variant",
                "value": factor,
                "effect": "IDENTITY" if factor == 1.0 else "APPLIED",
                **_note(record),
            }
        )

    for field in ("period_demand_multipliers", "raw_material_price_multipliers"):
        slot = variant.get(field)
        if isinstance(slot, dict) and not slot:
            variant.pop(field, None)


def _compile_site_states(
    frames: Mapping[str, pd.DataFrame],
    variant: dict[str, Any],
    applied: list[dict[str, Any]],
) -> None:
    states: dict[str, str] = {}
    initially_open: dict[str, bool] = {}
    for index, record in enumerate(_records(frames, SITE_STATE_TABLE)):
        label = f"{SITE_STATE_TABLE}[{index}]"
        site_id = _text(record.get("site_id"), label=f"{label}.site_id")
        if site_id == "*":
            raise AssumptionCompileError(REASON_INVALID, f"{label} 的 site_id 不得为 *")
        inclusion = _text(record.get("inclusion_type"), label=f"{label}.inclusion_type").upper()
        if inclusion not in registry.FACILITY_INCLUSION_TYPES:
            raise AssumptionCompileError(
                REASON_INVALID,
                f"{label} 的三态取值非法：{inclusion!r}"
                f"（可选 {' / '.join(registry.FACILITY_INCLUSION_TYPES)}）",
            )
        if site_id in states and states[site_id] != inclusion:
            raise AssumptionCompileError(
                REASON_CONFLICT,
                f"{label} 与同假设集内站点 {site_id} 的另一条三态矛盾"
                f"（{states[site_id]} vs {inclusion}），不按顺序覆盖",
            )
        states[site_id] = inclusion
        applied.append(
            {
                "source_table": SITE_STATE_TABLE,
                "assumption_type": SITE_STATE_ASSUMPTION_TYPE,
                "scope": "BY_SITE",
                "target_id": site_id,
                "field": "candidate_site_states",
                "channel": "variant",
                "value": inclusion,
                "effect": "APPLIED",
                **_note(record),
            }
        )

        raw_open = record.get("initially_open")
        if _empty(raw_open):
            continue
        flag = _bool(raw_open, label=f"{label}.initially_open")
        if site_id in initially_open and initially_open[site_id] != flag:
            raise AssumptionCompileError(
                REASON_CONFLICT,
                f"{label} 与同假设集内站点 {site_id} 的初始开闭状态矛盾"
                f"（{initially_open[site_id]} vs {flag}），不按顺序覆盖",
            )
        initially_open[site_id] = flag
        applied.append(
            {
                "source_table": SITE_STATE_TABLE,
                "assumption_type": SITE_STATE_ASSUMPTION_TYPE,
                "scope": "BY_SITE",
                "target_id": site_id,
                "field": "initially_open",
                "channel": "variant",
                "value": flag,
                "effect": "APPLIED",
                **_note(record),
            }
        )

    if states:
        variant["candidate_site_states"] = dict(states)
    if initially_open:
        variant["initially_open"] = dict(initially_open)


def _compile_run_params(
    frames: Mapping[str, pd.DataFrame],
    config: dict[str, Any],
    applied: list[dict[str, Any]],
) -> None:
    rows = _records(frames, RUN_PARAM_TABLE)
    if len(rows) > 1:
        raise AssumptionCompileError(
            REASON_CONFLICT,
            f"{RUN_PARAM_TABLE} 同一假设集至多一行，实际 {len(rows)} 行"
            "（全局 WACC / 目标模式不允许出现两个不同取值）",
        )
    if not rows:
        return
    record = rows[0]
    label = f"{RUN_PARAM_TABLE}[0]"
    raw_wacc = record.get("wacc_annual_rate")
    raw_mode = record.get("objective_mode")
    if _empty(raw_wacc) and _empty(raw_mode):
        raise AssumptionCompileError(
            REASON_INVALID, f"{label} 未给出 wacc_annual_rate 与 objective_mode 任何取值（空行无意义）"
        )

    if not _empty(raw_wacc):
        if isinstance(raw_wacc, bool):
            raise AssumptionCompileError(REASON_INVALID, f"{label}.wacc_annual_rate 必须是有限非负数")
        try:
            wacc = float(raw_wacc)
        except (TypeError, ValueError) as exc:
            raise AssumptionCompileError(
                REASON_INVALID, f"{label}.wacc_annual_rate 必须是有限非负数：{raw_wacc!r}"
            ) from exc
        if not math.isfinite(wacc) or wacc < 0:
            raise AssumptionCompileError(
                REASON_INVALID, f"{label}.wacc_annual_rate 必须是有限非负数：{raw_wacc!r}"
            )
        effect = "IDENTITY" if wacc == DEFAULT_WACC_ANNUAL_RATE else "APPLIED"
        if effect == "APPLIED":
            config["wacc_annual_rate"] = wacc
        applied.append(
            {
                "source_table": RUN_PARAM_TABLE,
                "assumption_type": WACC_ASSUMPTION_TYPE,
                "scope": "GLOBAL",
                "target_id": "*",
                "field": "wacc_annual_rate",
                "channel": "config",
                "value": wacc,
                "effect": effect,
                **_note(record),
            }
        )

    if not _empty(raw_mode):
        mode = str(raw_mode).strip().upper()
        if mode not in registry.ASSUMPTION_OBJECTIVE_MODES:
            raise AssumptionCompileError(
                REASON_INVALID,
                f"{label}.objective_mode 取值非法：{mode!r}"
                f"（可选 {' / '.join(registry.ASSUMPTION_OBJECTIVE_MODES)}）",
            )
        effect = "IDENTITY" if mode == DEFAULT_OBJECTIVE_MODE else "APPLIED"
        if effect == "APPLIED":
            config["objective_mode"] = mode
        applied.append(
            {
                "source_table": RUN_PARAM_TABLE,
                "assumption_type": OBJECTIVE_ASSUMPTION_TYPE,
                "scope": "GLOBAL",
                "target_id": "*",
                "field": "objective_mode",
                "channel": "config",
                "value": mode,
                "effect": effect,
                **_note(record),
            }
        )


# ---------------------------------------------------------------------------
# 合并规则：台账作公共商业假设底座、变体 / 矩阵作策略叠加
# ---------------------------------------------------------------------------


def merge_ledger_with_variant(
    compilation: AssumptionCompilation,
    variant: Mapping[str, Any] | None = None,
    *,
    base_config: Mapping[str, Any] | None = None,
) -> AssumptionMerge:
    """把台账编译结果与单个变体（含其 ``config``）及请求级 ``config`` 合并。

    优先级（后者胜出，逐条记入 ``merge_conflicts``）：

    1. 请求级 ``base_config``（技术参数） < 台账 ``config``（已确认商业假设底座，不被请求默认配置
       静默覆盖）；
    2. 台账 ``variant`` 字段 < 变体同字段（策略叠加；**同字段整体覆盖，不做逐键合并**）；
    3. 台账 ``config`` < 变体 ``config``（策略叠加）。
    """
    raw_variant = dict(variant or {})
    variant_config = dict(raw_variant.pop("config", {}) or {})
    conflicts: list[dict[str, Any]] = []

    merged_variant = dict(compilation.variant)
    for field in sorted(set(compilation.variant) | set(raw_variant)):
        if field not in raw_variant:
            continue
        if field in compilation.variant and compilation.variant[field] != raw_variant[field]:
            conflicts.append(
                {
                    "channel": "variant",
                    "field": field,
                    "ledger_value": _plain(compilation.variant[field]),
                    "override_value": _plain(raw_variant[field]),
                    "winner": "VARIANT",
                    "rule": "变体同字段整体覆盖台账底座（策略叠加，不逐键合并）",
                }
            )
        merged_variant[field] = raw_variant[field]

    merged_config = dict(base_config or {})
    for field in sorted(compilation.config):
        value = compilation.config[field]
        if field in merged_config and merged_config[field] != value:
            conflicts.append(
                {
                    "channel": "config",
                    "field": field,
                    "ledger_value": _plain(value),
                    "override_value": _plain(merged_config[field]),
                    "winner": "LEDGER",
                    "rule": "台账商业假设底座优先于请求级 config（不静默覆盖已确认假设）",
                }
            )
        merged_config[field] = value
    for field in sorted(variant_config):
        value = variant_config[field]
        if field in compilation.config and compilation.config[field] != value:
            conflicts.append(
                {
                    "channel": "config",
                    "field": field,
                    "ledger_value": _plain(compilation.config[field]),
                    "override_value": _plain(value),
                    "winner": "VARIANT",
                    "rule": "变体 config 覆盖台账底座（策略叠加）",
                }
            )
        merged_config[field] = value

    return AssumptionMerge(
        variant=merged_variant,
        config=merged_config,
        merge_conflicts=tuple(conflicts),
    )


# ---------------------------------------------------------------------------
# 留痕块（请求 → 子进程 → result.json）
# ---------------------------------------------------------------------------


def build_assumption_block(
    *,
    assumption_set_id: str,
    version_hash: str,
    confirmed: bool,
    applied_assumptions: Sequence[Mapping[str, Any]],
    merge_conflicts: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """构造随请求下发、并由子进程写入 ``result.json`` 的假设集留痕块。"""
    return {
        "assumption_set_id": str(assumption_set_id),
        "assumption_version_hash": str(version_hash),
        "assumption_set_confirmed": bool(confirmed),
        "applied_assumptions": [dict(item) for item in applied_assumptions],
        "merge_conflicts": [dict(item) for item in merge_conflicts],
    }


def validate_assumption_block(raw: Any) -> dict[str, Any]:
    """校验请求中的假设集留痕块（未知字段 / 类型不符一律 fail-closed）。"""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise AssumptionCompileError(REASON_INVALID, "assumption 必须是对象")
    if not raw:
        return {}
    unknown = sorted(set(raw) - set(ASSUMPTION_BLOCK_FIELDS))
    if unknown:
        raise AssumptionCompileError(
            REASON_INVALID, f"assumption 含未知字段：{unknown}（可选 {list(ASSUMPTION_BLOCK_FIELDS)}）"
        )
    set_id = raw.get("assumption_set_id")
    version_hash = raw.get("assumption_version_hash")
    confirmed = raw.get("assumption_set_confirmed")
    applied = raw.get("applied_assumptions") or []
    conflicts = raw.get("merge_conflicts") or []
    if not isinstance(set_id, str) or not set_id.strip():
        raise AssumptionCompileError(REASON_INVALID, "assumption.assumption_set_id 必须是非空字符串")
    if not isinstance(version_hash, str) or not version_hash.strip():
        raise AssumptionCompileError(
            REASON_INVALID, "assumption.assumption_version_hash 必须是非空字符串"
        )
    if not isinstance(confirmed, bool):
        raise AssumptionCompileError(REASON_INVALID, "assumption.assumption_set_confirmed 必须是布尔值")
    if isinstance(applied, (str, bytes)) or not isinstance(applied, Sequence):
        raise AssumptionCompileError(REASON_INVALID, "assumption.applied_assumptions 必须是列表")
    if isinstance(conflicts, (str, bytes)) or not isinstance(conflicts, Sequence):
        raise AssumptionCompileError(REASON_INVALID, "assumption.merge_conflicts 必须是列表")
    for index, item in enumerate(applied):
        if not isinstance(item, Mapping):
            raise AssumptionCompileError(
                REASON_INVALID, f"assumption.applied_assumptions[{index}] 必须是对象"
            )
    for index, item in enumerate(conflicts):
        if not isinstance(item, Mapping):
            raise AssumptionCompileError(REASON_INVALID, f"assumption.merge_conflicts[{index}] 必须是对象")
    return {
        "assumption_set_id": set_id.strip(),
        "assumption_version_hash": version_hash.strip(),
        "assumption_set_confirmed": confirmed,
        "applied_assumptions": [dict(item) for item in applied],
        "merge_conflicts": [dict(item) for item in conflicts],
    }


# ---------------------------------------------------------------------------
# 三向经营权衡预设（只组合既有 config 旋钮，不改 NO 内核、不臆造数值）
# ---------------------------------------------------------------------------

#: 预设描述：``required_params`` 中的数值槽位必须由调用方显式给出（缺参 fail-closed）
TRADEOFF_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "preset_id": "PROFIT_FIRST",
        "label": "利润优先",
        "intent": "以总利润最大化为目标（收入以负系数进入目标），成本口径不变",
        "config": {"objective_mode": "MAX_PROFIT"},
        "required_params": (),
    },
    {
        "preset_id": "CASH_FIRST",
        "label": "现金流优先",
        "intent": "在利润目标上叠加库存资金成本（WACC），压降期末库存货值占用",
        "config": {"objective_mode": "MAX_PROFIT", "wacc_annual_rate": None},
        "required_params": ("wacc_annual_rate",),
    },
    {
        "preset_id": "DELIVERY_RESILIENCE",
        "label": "交付韧性优先",
        "intent": "允许缺货但设服务下限，把交付韧性写进目标与约束",
        "config": {"allow_unmet_demand": True, "min_service_level": None},
        "required_params": ("min_service_level",),
    },
)


def _preset_param(name: str, params: Mapping[str, Any]) -> Any:
    if name not in params or _empty(params.get(name)):
        raise AssumptionCompileError(
            REASON_INVALID,
            f"三向经营权衡预设需要显式参数 {name!r}（不臆造数值，缺参 fail-closed）",
        )
    value = params[name]
    if isinstance(value, bool):
        raise AssumptionCompileError(REASON_INVALID, f"预设参数 {name!r} 必须是有限数：{value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise AssumptionCompileError(
            REASON_INVALID, f"预设参数 {name!r} 必须是有限数：{value!r}"
        ) from exc
    if not math.isfinite(number):
        raise AssumptionCompileError(REASON_INVALID, f"预设参数 {name!r} 必须是有限数：{value!r}")
    if name == "wacc_annual_rate" and number <= 0:
        raise AssumptionCompileError(
            REASON_INVALID, "预设参数 'wacc_annual_rate' 必须大于 0（=0 时现金流优先预设退化为利润优先）"
        )
    if name == "min_service_level" and not 0.0 < number <= 1.0:
        raise AssumptionCompileError(REASON_INVALID, "预设参数 'min_service_level' 必须在 (0, 1] 区间")
    return number


def tradeoff_presets(params: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """返回三向经营权衡预设；给出 ``params`` 时把必填数值槽位物化为可直接下发的 config。

    未给 ``params`` 时只返回描述（``config`` 中待填槽位为 ``null``，``required_params`` 列出必填项）。
    """
    if params is not None and not isinstance(params, Mapping):
        raise AssumptionCompileError(REASON_INVALID, "params 必须是对象")
    out: list[dict[str, Any]] = []
    for preset in TRADEOFF_PRESETS:
        config = dict(preset["config"])
        required = tuple(preset["required_params"])
        pending: list[str] = []
        if params is not None:
            for name in required:
                config[name] = _preset_param(name, params)
        else:
            pending = [name for name in required if config.get(name) is None]
        out.append(
            {
                "preset_id": preset["preset_id"],
                "label": preset["label"],
                "intent": preset["intent"],
                "config": config,
                "required_params": list(required),
                "pending_params": pending,
                "materialized": params is not None,
            }
        )
    return out


def tradeoff_batch_variants(params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """把三向预设物化为可直接传给 ``/batches`` 的 ``variants`` 列表（``variant_id`` + ``config``）。"""
    return [
        {
            "variant_id": f"tradeoff_{str(item['preset_id']).lower()}",
            "label": str(item["label"]),
            "config": dict(item["config"]),
        }
        for item in tradeoff_presets(params)
    ]


__all__ = [
    "ASSUMPTION_BLOCK_FIELDS",
    "DEFAULT_OBJECTIVE_MODE",
    "DEFAULT_WACC_ANNUAL_RATE",
    "DETAIL_TABLE",
    "REASON_CONFLICT",
    "REASON_INVALID",
    "RUN_PARAM_TABLE",
    "SITE_STATE_TABLE",
    "TRADEOFF_PRESETS",
    "AssumptionCompilation",
    "AssumptionCompileError",
    "AssumptionMerge",
    "build_assumption_block",
    "compile_assumption_frames",
    "merge_ledger_with_variant",
    "tradeoff_batch_variants",
    "tradeoff_presets",
    "validate_assumption_block",
]
