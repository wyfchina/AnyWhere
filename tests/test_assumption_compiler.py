"""Phase 4 / 4.2-3：商业假设台账 → overlay / config 确定性编译器单元验收。

覆盖 4.2-3 验收门槛的**编译器与合并规则侧**（四入口端到端见 ``tests/test_headless_api.py`` /
``test_headless_cli.py`` / ``test_headless_sdk.py``）：

1. **全类型编译**：五类核心假设（需求增减 / 关税 / 候选站点取舍与初始状态 / WACC / 目标模式）
   确定性落到 ``apply_variant_overlay`` 可消费的变体字典与 ``NoRunConfig`` 配置覆盖；
2. **冲突与非法值 fail-closed**：同一（类型, 作用域, 目标）矛盾、同一站点三态矛盾、运行口径
   参数多行、非法取值一律抛 :class:`AssumptionCompileError`，绝不按顺序静默覆盖；
3. **零变更恒等**：空明细或全部条目等于默认值 → 不产生任何覆盖键，配置指纹逐字节不变；
4. **合并规则**：台账作公共商业假设底座、变体 / 矩阵作策略叠加，逐条冲突留痕；
5. **三向经营权衡预设**：只组合既有旋钮，数值槽位缺参 fail-closed；
6. **留痕块**：白名单校验，供 ``engine/headless/jobs.py`` 写入 ``result.json``。
"""

from __future__ import annotations

import math
from typing import Any

import pandas as pd
import pytest

from engine import schema_registry as registry
from engine.assumption_compiler import (
    ASSUMPTION_BLOCK_FIELDS,
    REASON_CONFLICT,
    REASON_INVALID,
    TRADEOFF_PRESETS,
    AssumptionCompileError,
    build_assumption_block,
    compile_assumption_frames,
    merge_ledger_with_variant,
    tradeoff_batch_variants,
    tradeoff_presets,
    validate_assumption_block,
)
from engine.assumption_gate import normalize_assumption_frames
from engine.headless.inputs import VARIANT_FIELDS
from engine.headless.jobs import build_no_config
from engine.no.contracts import NoRunConfig

HEADER = {
    "project_id": "P1",
    "scenario_id": "BASE",
    "assumption_set_id": "AS1",
    "name": "2027 高管假设集",
}


def _detail(**overrides: Any) -> dict[str, Any]:
    row = {
        "assumption_set_id": "AS1",
        "assumption_type": "DEMAND_CHANGE",
        "scope": "GLOBAL",
        "target_id": "*",
        "multiplier": 1.2,
    }
    row.update(overrides)
    return row


def _frames(payload: dict[str, Any]) -> dict[str, pd.DataFrame]:
    """走统一校验（含 registry 条件规则）；调用方负责断言 ``report.blocking``。"""
    frames, _report = normalize_assumption_frames({"assumption_set": HEADER, **payload})
    return frames


def _frames_unchecked(payload: dict[str, Any]) -> dict[str, pd.DataFrame]:
    """绕过统一校验直接造帧（模拟「库里已有脏行」），用于验证编译器自身的 fail-closed。"""
    tables: dict[str, pd.DataFrame] = {
        "business_assumption_sets": pd.DataFrame([HEADER]),
        "business_assumptions": pd.DataFrame(payload.get("assumptions") or []),
        "aop_targets": pd.DataFrame(payload.get("aop_targets") or []),
        "business_assumption_site_states": pd.DataFrame(payload.get("site_states") or []),
        "business_assumption_run_params": pd.DataFrame(payload.get("run_params") or []),
    }
    return tables


# ---------------------------------------------------------------- 1 全类型编译


def test_compile_all_assumption_types_into_overlay_and_config() -> None:
    frames = _frames(
        {
            "assumptions": [
                _detail(assumption_type="DEMAND_CHANGE", scope="GLOBAL", target_id="*", multiplier=1.2),
                _detail(assumption_type="DEMAND_CHANGE", scope="BY_PERIOD", target_id="2", multiplier=0.8),
                _detail(assumption_type="TARIFF_RATE", scope="GLOBAL", target_id="*", multiplier=1.05),
                _detail(
                    assumption_type="RAW_MATERIAL_PRICE",
                    scope="GLOBAL",
                    target_id="*",
                    multiplier=1.1,
                ),
                _detail(
                    assumption_type="RAW_MATERIAL_PRICE",
                    scope="BY_RAW_SKU",
                    target_id="RM-01",
                    multiplier=1.3,
                ),
            ],
            "site_states": [
                {
                    "assumption_set_id": "AS1",
                    "site_id": "DC_02",
                    "inclusion_type": "CONSIDER",
                    "initially_open": False,
                    "note": "二期候选",
                },
                {"assumption_set_id": "AS1", "site_id": "DC_03", "inclusion_type": "EXCLUDE"},
            ],
            "run_params": [
                {
                    "assumption_set_id": "AS1",
                    "wacc_annual_rate": 0.08,
                    "objective_mode": "MAX_PROFIT",
                }
            ],
        }
    )
    compiled = compile_assumption_frames(frames)

    assert compiled.variant == {
        "demand_multiplier": 1.2,
        "period_demand_multipliers": {"2": 0.8},
        "tariff_multiplier": 1.05,
        "raw_material_price_multiplier": 1.1,
        "raw_material_price_multipliers": {"RM-01": 1.3},
        "candidate_site_states": {"DC_02": "CONSIDER", "DC_03": "EXCLUDE"},
        "initially_open": {"DC_02": False},
    }
    assert compiled.config == {"wacc_annual_rate": 0.08, "objective_mode": "MAX_PROFIT"}
    # 输出的每个 overlay 键都必须是 overlay 白名单成员（否则子进程会 fail-closed）
    assert set(compiled.variant) <= set(VARIANT_FIELDS)
    # 输出的每个配置键都必须能被 NoRunConfig 接受（未知字段 → CONFIG_INVALID）
    config = build_no_config(compiled.config)
    assert config.wacc_annual_rate == 0.08
    assert config.objective_mode == "MAX_PROFIT"

    applied = compiled.applied_assumptions
    assert all(item["effect"] == "APPLIED" for item in applied)
    channels = {(item["channel"], item["field"]) for item in applied}
    assert ("config", "wacc_annual_rate") in channels
    assert ("config", "objective_mode") in channels
    assert ("variant", "candidate_site_states") in channels
    assert ("variant", "initially_open") in channels
    # 留痕逐条可追溯到来源表
    assert {item["source_table"] for item in applied} == {
        "business_assumptions",
        "business_assumption_site_states",
        "business_assumption_run_params",
    }


def test_compile_is_deterministic_and_row_order_independent() -> None:
    payload = {
        "assumptions": [
            _detail(assumption_type="DEMAND_CHANGE", scope="GLOBAL", target_id="*", multiplier=1.2),
            _detail(assumption_type="TARIFF_RATE", scope="GLOBAL", target_id="*", multiplier=1.05),
        ],
        "site_states": [
            {"assumption_set_id": "AS1", "site_id": "DC_02", "inclusion_type": "CONSIDER"},
            {"assumption_set_id": "AS1", "site_id": "DC_03", "inclusion_type": "EXCLUDE"},
        ],
        "run_params": [
            {"assumption_set_id": "AS1", "wacc_annual_rate": 0.08, "objective_mode": "MAX_PROFIT"}
        ],
    }
    forward = compile_assumption_frames(_frames(payload))
    reversed_payload = {
        "assumptions": list(reversed(payload["assumptions"])),
        "site_states": list(reversed(payload["site_states"])),
        "run_params": payload["run_params"],
    }
    backward = compile_assumption_frames(_frames(reversed_payload))
    assert forward.to_dict() == backward.to_dict()
    assert compile_assumption_frames(_frames(payload)).to_dict() == forward.to_dict()


def test_compile_emits_nothing_for_empty_ledger() -> None:
    compiled = compile_assumption_frames(_frames({}))
    assert compiled.variant == {}
    assert compiled.config == {}
    assert compiled.applied_assumptions == ()
    # 零变更恒等：默认配置的指纹逐字节不变（ADR-P4-07）
    assert build_no_config(compiled.config).fingerprint() == NoRunConfig().fingerprint()


def test_compile_identity_entries_leave_no_override_keys() -> None:
    """全部条目等于默认值（乘子 1.0 / WACC 0.0 / MIN_COST）→ 零覆盖，但留痕可审计。"""
    compiled = compile_assumption_frames(
        _frames(
            {
                "assumptions": [
                    _detail(assumption_type="DEMAND_CHANGE", multiplier=1.0),
                    _detail(assumption_type="TARIFF_RATE", multiplier=1.0),
                    _detail(
                        assumption_type="RAW_MATERIAL_PRICE",
                        scope="BY_RAW_SKU",
                        target_id="RM-01",
                        multiplier=1.0,
                    ),
                ],
                "run_params": [
                    {"assumption_set_id": "AS1", "wacc_annual_rate": 0.0, "objective_mode": "MIN_COST"}
                ],
            }
        )
    )
    assert compiled.variant == {}
    assert compiled.config == {}
    assert {item["effect"] for item in compiled.applied_assumptions} == {"IDENTITY"}
    assert len(compiled.applied_assumptions) == 5  # 3 条乘子 + WACC + 目标模式
    assert build_no_config(compiled.config).fingerprint() == NoRunConfig().fingerprint()


# ---------------------------------------------------------------- 2 fail-closed


@pytest.mark.parametrize(
    "payload",
    [
        # 同一（类型, 作用域, 目标）两条且取值矛盾
        {
            "assumptions": [
                _detail(assumption_type="DEMAND_CHANGE", multiplier=1.2),
                _detail(assumption_type="DEMAND_CHANGE", multiplier=1.4),
            ]
        },
        # 全局 WACC 出现两个不同值（两行运行口径参数）
        {
            "run_params": [
                {"assumption_set_id": "AS1", "wacc_annual_rate": 0.08},
                {"assumption_set_id": "AS1", "wacc_annual_rate": 0.05},
            ]
        },
        # 同一站点既 INCLUDE 又 EXCLUDE
        {
            "site_states": [
                {"assumption_set_id": "AS1", "site_id": "DC_02", "inclusion_type": "INCLUDE"},
                {"assumption_set_id": "AS1", "site_id": "DC_02", "inclusion_type": "EXCLUDE"},
            ]
        },
        # 同一站点初始开闭状态矛盾
        {
            "site_states": [
                {
                    "assumption_set_id": "AS1",
                    "site_id": "DC_02",
                    "inclusion_type": "CONSIDER",
                    "initially_open": True,
                },
                {
                    "assumption_set_id": "AS1",
                    "site_id": "DC_02",
                    "inclusion_type": "CONSIDER",
                    "initially_open": False,
                },
            ]
        },
    ],
)
def test_compile_fails_closed_on_conflicts(payload: dict[str, Any]) -> None:
    """矛盾条目直接报错阻断，绝不按顺序静默覆盖（编译器自身兜底，不依赖上游校验）。"""
    with pytest.raises(AssumptionCompileError) as excinfo:
        compile_assumption_frames(_frames_unchecked(payload))
    assert excinfo.value.code == REASON_CONFLICT


def test_conflicts_are_also_blocked_before_compile_by_registry() -> None:
    """上游统一校验（重复键）先拦一层：门禁侧在确认 / 编译前即整批拒绝。

    即便脏行漏到编译器（例如库里已有脏数据），编译器仍然 fail-closed，不按顺序覆盖。
    """
    frames, report = normalize_assumption_frames(
        {
            "assumption_set": HEADER,
            "assumptions": [
                _detail(assumption_type="DEMAND_CHANGE", multiplier=1.2),
                _detail(assumption_type="DEMAND_CHANGE", multiplier=1.4),
            ],
        }
    )
    assert report.blocking is True
    assert any(issue.code == "E_DUPLICATE_KEY" for issue in report.errors)
    with pytest.raises(AssumptionCompileError) as excinfo:
        compile_assumption_frames(frames)
    assert excinfo.value.code == REASON_CONFLICT


@pytest.mark.parametrize(
    ("payload", "needle"),
    [
        ({"assumptions": [_detail(assumption_type="UNKNOWN_TYPE")]}, "未在 registry"),
        (
            {"assumptions": [_detail(assumption_type="TARIFF_RATE", scope="BY_RAW_SKU", target_id="RM-01")]},
            "不匹配",
        ),
        (
            {"assumptions": [_detail(scope="GLOBAL", target_id="DC_02")]},
            "target_id 必须是 *",
        ),
        (
            {
                "assumptions": [
                    _detail(assumption_type="DEMAND_CHANGE", scope="BY_PERIOD", target_id="*")
                ]
            },
            "不得为 *",
        ),
        (
            {
                "assumptions": [
                    _detail(assumption_type="DEMAND_CHANGE", scope="BY_PERIOD", target_id="Q3")
                ]
            },
            "期序整数",
        ),
        ({"assumptions": [_detail(multiplier=0.0)]}, "有限正数"),
        ({"assumptions": [_detail(multiplier=-1.5)]}, "有限正数"),
        ({"assumptions": [_detail(multiplier=math.inf)]}, "有限正数"),
        ({"assumptions": [_detail(multiplier=math.nan)]}, "有限正数"),
        ({"assumptions": [_detail(multiplier=True)]}, "有限正数"),
        ({"run_params": [{"assumption_set_id": "AS1", "wacc_annual_rate": -0.01}]}, "非负"),
        ({"run_params": [{"assumption_set_id": "AS1", "objective_mode": "MAX_REVENUE"}]}, "非法"),
        ({"run_params": [{"assumption_set_id": "AS1"}]}, "空行无意义"),
        (
            {"site_states": [{"assumption_set_id": "AS1", "site_id": "*", "inclusion_type": "INCLUDE"}]},
            "不得为 *",
        ),
        (
            {
                "site_states": [
                    {"assumption_set_id": "AS1", "site_id": "DC_02", "inclusion_type": "MAYBE"}
                ]
            },
            "三态取值非法",
        ),
        (
            {
                "site_states": [
                    {
                        "assumption_set_id": "AS1",
                        "site_id": "DC_02",
                        "inclusion_type": "INCLUDE",
                        "initially_open": "sometimes",
                    }
                ]
            },
            "布尔值",
        ),
    ],
)
def test_compile_fails_closed_on_invalid_values(payload: dict[str, Any], needle: str) -> None:
    with pytest.raises(AssumptionCompileError) as excinfo:
        compile_assumption_frames(_frames_unchecked(payload))
    assert excinfo.value.code == REASON_INVALID
    assert needle in excinfo.value.message


def test_compile_rejects_non_mapping_frames() -> None:
    with pytest.raises(AssumptionCompileError) as excinfo:
        compile_assumption_frames([])  # type: ignore[arg-type]
    assert excinfo.value.code == REASON_INVALID


def test_type_scope_pairing_is_single_source_of_truth() -> None:
    """编译器不写第二份配对规则：与 registry.ASSUMPTION_TYPE_SCOPES 完全一致。"""
    for assumption_type, scopes in registry.ASSUMPTION_TYPE_SCOPES.items():
        for scope in scopes:
            target = "*" if scope == "GLOBAL" else ("0" if scope == "BY_PERIOD" else "RM-01")
            compiled = compile_assumption_frames(
                _frames_unchecked(
                    {
                        "assumptions": [
                            _detail(
                                assumption_type=assumption_type,
                                scope=scope,
                                target_id=target,
                                multiplier=1.1,
                            )
                        ]
                    }
                )
            )
            assert compiled.applied_assumptions[0]["assumption_type"] == assumption_type


# ---------------------------------------------------------------- 3 合并规则


def _ledger_compilation() -> Any:
    return compile_assumption_frames(
        _frames(
            {
                "assumptions": [
                    _detail(assumption_type="DEMAND_CHANGE", multiplier=1.2),
                    _detail(assumption_type="TARIFF_RATE", multiplier=1.05),
                ],
                "site_states": [
                    {"assumption_set_id": "AS1", "site_id": "DC_02", "inclusion_type": "CONSIDER"}
                ],
                "run_params": [
                    {"assumption_set_id": "AS1", "wacc_annual_rate": 0.08, "objective_mode": "MAX_PROFIT"}
                ],
            }
        )
    )


def test_merge_keeps_ledger_as_base_and_variant_as_overlay() -> None:
    merged = merge_ledger_with_variant(
        _ledger_compilation(),
        {"variant_id": "v1", "label": "策略叠加"},
        base_config={"period_days": 7},
    )
    assert merged.variant["demand_multiplier"] == 1.2
    assert merged.variant["tariff_multiplier"] == 1.05
    assert merged.variant["candidate_site_states"] == {"DC_02": "CONSIDER"}
    assert merged.variant["variant_id"] == "v1"
    assert merged.config == {"period_days": 7, "wacc_annual_rate": 0.08, "objective_mode": "MAX_PROFIT"}
    assert merged.merge_conflicts == ()


def test_merge_variant_field_wins_and_is_traced() -> None:
    merged = merge_ledger_with_variant(
        _ledger_compilation(),
        {"variant_id": "v1", "demand_multiplier": 1.5},
    )
    assert merged.variant["demand_multiplier"] == 1.5  # 变体胜出（策略叠加）
    conflicts = [item for item in merged.merge_conflicts if item["field"] == "demand_multiplier"]
    assert len(conflicts) == 1
    assert conflicts[0]["winner"] == "VARIANT"
    assert conflicts[0]["ledger_value"] == 1.2
    assert conflicts[0]["override_value"] == 1.5
    assert conflicts[0]["channel"] == "variant"


def test_merge_ledger_beats_request_level_config_and_variant_config_beats_ledger() -> None:
    merged = merge_ledger_with_variant(
        _ledger_compilation(),
        {"variant_id": "v1", "config": {"objective_mode": "MIN_COST"}},
        base_config={"wacc_annual_rate": 0.01, "objective_mode": "MIN_COST"},
    )
    assert merged.config["wacc_annual_rate"] == 0.08  # 台账胜出请求级 config
    assert merged.config["objective_mode"] == "MIN_COST"  # 变体 config 胜出台账
    by_field = {item["field"]: item for item in merged.merge_conflicts}
    assert by_field["wacc_annual_rate"]["winner"] == "LEDGER"
    assert by_field["objective_mode"]["winner"] == "VARIANT"


def test_merge_variant_field_replaces_ledger_field_wholesale() -> None:
    """同字段整体覆盖、不做逐键合并（避免台账与策略在同字段内静默混合）。"""
    compiled = compile_assumption_frames(
        _frames(
            {
                "site_states": [
                    {"assumption_set_id": "AS1", "site_id": "DC_02", "inclusion_type": "CONSIDER"},
                    {"assumption_set_id": "AS1", "site_id": "DC_03", "inclusion_type": "EXCLUDE"},
                ]
            }
        )
    )
    merged = merge_ledger_with_variant(
        compiled, {"variant_id": "v1", "candidate_site_states": {"DC_04": "INCLUDE"}}
    )
    assert merged.variant["candidate_site_states"] == {"DC_04": "INCLUDE"}
    assert [item["field"] for item in merged.merge_conflicts] == ["candidate_site_states"]


# ---------------------------------------------------------------- 4 三向预设


def test_tradeoff_presets_describe_required_params_without_inventing_numbers() -> None:
    presets = tradeoff_presets()
    assert [item["preset_id"] for item in presets] == [
        "PROFIT_FIRST",
        "CASH_FIRST",
        "DELIVERY_RESILIENCE",
    ]
    by_id = {item["preset_id"]: item for item in presets}
    assert by_id["PROFIT_FIRST"]["config"] == {"objective_mode": "MAX_PROFIT"}
    assert by_id["PROFIT_FIRST"]["required_params"] == []
    assert by_id["CASH_FIRST"]["pending_params"] == ["wacc_annual_rate"]
    assert by_id["DELIVERY_RESILIENCE"]["pending_params"] == ["min_service_level"]
    assert all(item["materialized"] is False for item in presets)
    # 未给参数时不得输出任何臆造数值
    assert by_id["CASH_FIRST"]["config"]["wacc_annual_rate"] is None
    assert by_id["DELIVERY_RESILIENCE"]["config"]["min_service_level"] is None


def test_tradeoff_presets_materialize_explicit_params() -> None:
    variants = tradeoff_batch_variants({"wacc_annual_rate": 0.08, "min_service_level": 0.95})
    assert variants == [
        {"variant_id": "tradeoff_profit_first", "label": "利润优先", "config": {"objective_mode": "MAX_PROFIT"}},
        {
            "variant_id": "tradeoff_cash_first",
            "label": "现金流优先",
            "config": {"objective_mode": "MAX_PROFIT", "wacc_annual_rate": 0.08},
        },
        {
            "variant_id": "tradeoff_delivery_resilience",
            "label": "交付韧性优先",
            "config": {"allow_unmet_demand": True, "min_service_level": 0.95},
        },
    ]
    # 物化结果必须能被 NoRunConfig 接受（否则批跑会 CONFIG_INVALID）
    for variant in variants:
        build_no_config(variant["config"])


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"wacc_annual_rate": 0.08},
        {"min_service_level": 0.95},
        {"wacc_annual_rate": 0.0, "min_service_level": 0.95},
        {"wacc_annual_rate": -0.01, "min_service_level": 0.95},
        {"wacc_annual_rate": 0.08, "min_service_level": 1.5},
        {"wacc_annual_rate": 0.08, "min_service_level": 0.0},
        {"wacc_annual_rate": math.nan, "min_service_level": 0.95},
    ],
)
def test_tradeoff_presets_fail_closed_on_missing_or_invalid_params(params: dict[str, Any]) -> None:
    with pytest.raises(AssumptionCompileError) as excinfo:
        tradeoff_presets(params)
    assert excinfo.value.code == REASON_INVALID


def test_tradeoff_presets_reject_non_mapping_params() -> None:
    with pytest.raises(AssumptionCompileError):
        tradeoff_presets([0.08])  # type: ignore[arg-type]
    assert len(TRADEOFF_PRESETS) == 3


# ---------------------------------------------------------------- 5 留痕块


def test_assumption_block_round_trip() -> None:
    compiled = _ledger_compilation()
    merged = merge_ledger_with_variant(compiled, {"variant_id": "v1", "demand_multiplier": 1.5})
    block = build_assumption_block(
        assumption_set_id="AS1",
        version_hash="a" * 64,
        confirmed=True,
        applied_assumptions=compiled.applied_assumptions,
        merge_conflicts=merged.merge_conflicts,
    )
    assert set(block) == set(ASSUMPTION_BLOCK_FIELDS)
    validated = validate_assumption_block(block)
    assert validated["assumption_set_id"] == "AS1"
    assert validated["assumption_set_confirmed"] is True
    assert len(validated["applied_assumptions"]) == len(compiled.applied_assumptions)
    assert len(validated["merge_conflicts"]) == 1


def test_assumption_block_absent_is_noop() -> None:
    assert validate_assumption_block(None) == {}
    assert validate_assumption_block({}) == {}


@pytest.mark.parametrize(
    "block",
    [
        {"assumption_set_id": "AS1"},
        {"assumption_set_id": "", "assumption_version_hash": "x", "assumption_set_confirmed": False},
        {
            "assumption_set_id": "AS1",
            "assumption_version_hash": "x",
            "assumption_set_confirmed": "yes",
        },
        {
            "assumption_set_id": "AS1",
            "assumption_version_hash": "x",
            "assumption_set_confirmed": False,
            "applied_assumptions": "nope",
        },
        {
            "assumption_set_id": "AS1",
            "assumption_version_hash": "x",
            "assumption_set_confirmed": False,
            "applied_assumptions": ["not-an-object"],
        },
        {
            "assumption_set_id": "AS1",
            "assumption_version_hash": "x",
            "assumption_set_confirmed": False,
            "unknown_field": 1,
        },
        "not-a-mapping",
    ],
)
def test_assumption_block_fail_closed(block: Any) -> None:
    with pytest.raises(AssumptionCompileError) as excinfo:
        validate_assumption_block(block)
    assert excinfo.value.code == REASON_INVALID
