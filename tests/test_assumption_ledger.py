"""Phase 4 / 4.1-2：商业假设台账 + AOP 目标 + 确认门禁 + 原料价格 overlay 单元验收。

覆盖 4.1-2 验收门槛的**规则与门禁侧**（四入口端到端见
``tests/test_headless_api.py`` / ``test_headless_cli.py`` / ``test_headless_sdk.py`` /
``test_headless_mcp.py``）：

1. **单一真相源**：假设集三表与枚举登记在 ``engine/schema_registry.py``，校验统一由
   ``engine.validation_service`` 执行；``AOP_METRICS`` 与 ``financial_gap.METRIC_*`` 一致性守护；
2. **Q8-A 零破坏**：只新增独立表，写入假设集前后既有表结构逐列不变；
3. **版本哈希**：行序无关、值变则哈希变；
4. **确认门禁**：未确认 ``409 NOT_CONFIRMED`` / 确认后修改 ``409 DATA_CHANGED`` /
   存在 ``ERROR`` ``422``，且**不存在任何绕过参数**；
5. **原料价格 overlay**：未传或 ``=1.0`` 零变更；非法乘子 / 底表缺失 / 未登记物料一律 fail-closed。
"""

from __future__ import annotations

import inspect
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from engine import schema_registry as registry
from engine.assumption_gate import (
    HASH_VERSION,
    REASON_DATA_CHANGED,
    REASON_NOT_CONFIRMED,
    REASON_OK,
    REASON_VALIDATION_ERROR,
    AssumptionPayloadError,
    aop_target_from_frame,
    compute_assumption_set_hash,
    confirm_assumption_set,
    evaluate_assumption_gate,
    load_assumption_frames,
    normalize_assumption_frames,
)
from engine.headless.inputs import (
    RAW_PRICE_TABLES,
    VARIANT_FIELDS,
    InputMaterializeError,
    apply_variant_overlay,
)
from engine.no.postprocess.financial_gap import (
    METRIC_GROSS_PROFIT,
    METRIC_OTIF,
    METRIC_REVENUE,
    METRIC_WORKING_CAPITAL,
)
from engine.storage.repository import (
    get_assumption_set_confirmation,
    init_project_db,
    load_business_assumption_set,
    save_business_assumption_set,
)

NEW_TABLES = (
    "business_assumption_sets",
    "business_assumptions",
    "aop_targets",
    # 4.2-3：Q8-A 只增不改的两张独立表（候选站点取舍 / 运行口径参数）
    "business_assumption_site_states",
    "business_assumption_run_params",
)
NEW_ORM_TABLES = (*NEW_TABLES, "assumption_set_confirmations")


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "assumption_set": {
            "project_id": "P1",
            "scenario_id": "BASE",
            "assumption_set_id": "AS1",
            "name": "2027 基准假设集",
        },
        "assumptions": [
            {
                "assumption_set_id": "AS1",
                "assumption_type": "RAW_MATERIAL_PRICE",
                "scope": "GLOBAL",
                "target_id": "*",
                "multiplier": 1.15,
            },
            {
                "assumption_set_id": "AS1",
                "assumption_type": "RAW_MATERIAL_PRICE",
                "scope": "BY_RAW_SKU",
                "target_id": "RM-01",
            },
        ],
        "aop_targets": [
            {"assumption_set_id": "AS1", "metric": "revenue_cny", "target_value": 1000.0},
            {"assumption_set_id": "AS1", "metric": "otif_ratio", "target_value": 0.95},
        ],
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------- 1 registry 登记


def test_registry_registers_ledger_tables_and_enums() -> None:
    """假设集五表已登记且**未**混入首期批准表；枚举与计算层指标口径一致。

    4.2-3 显式登记的断言变更（原 ``test_registry_registers_three_tables_and_enums``）：
    表集合由三张扩为五张、``ASSUMPTION_TYPES`` / ``ASSUMPTION_SCOPES`` 扩为 4.2-3 口径。
    """
    assert set(registry.BUSINESS_ASSUMPTION_TABLE_NAMES) == set(NEW_TABLES)
    names = set(registry.list_table_names())
    assert set(NEW_TABLES) <= names
    assert not set(NEW_TABLES) & set(registry.APPROVED_TABLE_NAMES)

    assert registry.ASSUMPTION_SET_STATUSES == ("DRAFT", "ACTIVE", "ARCHIVED")
    assert registry.ASSUMPTION_TYPES == ("RAW_MATERIAL_PRICE", "DEMAND_CHANGE", "TARIFF_RATE")
    assert registry.ASSUMPTION_SCOPES == ("GLOBAL", "BY_RAW_SKU", "BY_PERIOD")
    assert registry.ASSUMPTION_OBJECTIVE_MODES == ("MIN_COST", "MAX_PROFIT")
    # 类型 ↔ 作用域配对是唯一真相源，条件规则由它程序化派生
    assert registry.ASSUMPTION_TYPE_SCOPES == {
        "RAW_MATERIAL_PRICE": ("GLOBAL", "BY_RAW_SKU"),
        "DEMAND_CHANGE": ("GLOBAL", "BY_PERIOD"),
        "TARIFF_RATE": ("GLOBAL",),
    }
    assert set(registry.AOP_METRICS) == {
        METRIC_REVENUE,
        METRIC_GROSS_PROFIT,
        METRIC_WORKING_CAPITAL,
        METRIC_OTIF,
    }

    # 条件规则新增阈值（then_le）必须出现在元数据导出中，供前端 / 文档同源渲染
    meta = registry.describe_table_meta("aop_targets")
    rules = {rule["code"]: rule for rule in meta["conditional_rules"]}
    assert rules["E_CONDITIONAL"]["then_le"] == 1.0

    # 4.2-3：类型 ↔ 作用域条件规则按 ASSUMPTION_TYPE_SCOPES 派生（每类型一条）
    detail_meta = registry.describe_table_meta("business_assumptions")
    scope_rules = {
        rule["when_equals"]: rule["then_in"]
        for rule in detail_meta["conditional_rules"]
        if rule.get("when_field") == "assumption_type" and rule.get("then_field") == "scope"
    }
    assert scope_rules == {
        assumption_type: list(scopes)
        for assumption_type, scopes in registry.ASSUMPTION_TYPE_SCOPES.items()
    }


def test_new_ledger_tables_are_additive_and_registry_driven() -> None:
    """两张新表只做 Q8-A 新增；站点三态枚举与 registry 的选址枚举同源。"""
    site_rule = registry.get_table("business_assumption_site_states")
    param_rule = registry.get_table("business_assumption_run_params")
    assert [field.name for field in site_rule.fields] == [
        "assumption_set_id",
        "site_id",
        "inclusion_type",
        "initially_open",
        "note",
        "source",
    ]
    assert [field.name for field in param_rule.fields] == [
        "assumption_set_id",
        "wacc_annual_rate",
        "objective_mode",
        "note",
        "source",
    ]
    inclusion = next(f for f in site_rule.fields if f.name == "inclusion_type")
    assert inclusion.enum == registry.FACILITY_INCLUSION_TYPES
    mode = next(f for f in param_rule.fields if f.name == "objective_mode")
    assert mode.enum == registry.ASSUMPTION_OBJECTIVE_MODES
    wacc = next(f for f in param_rule.fields if f.name == "wacc_annual_rate")
    assert wacc.ge == 0.0 and wacc.required is False
    # Q8-A：两张新表都是独立新表，不与首期批准表或既有表列发生任何交集
    assert not {site_rule.name, param_rule.name} & set(registry.APPROVED_TABLE_NAMES)


def test_normalize_applies_registry_defaults() -> None:
    """缺省值由 registry 声明并由统一执行层回填（不另写第二套默认值）。"""
    frames, report = normalize_assumption_frames(_payload())
    assert report.blocking is False
    header = frames["business_assumption_sets"].to_dict(orient="records")[0]
    assert header["version"] == 1
    assert header["status"] == "DRAFT"
    details = frames["business_assumptions"].to_dict(orient="records")
    assert details[1]["multiplier"] == 1.0  # 未传 → registry 默认 1.0（零变更）


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"aop_targets": [{"assumption_set_id": "AS1", "metric": "otif_ratio", "target_value": 1.5}]}, "target_value"),
        (
            {
                "assumptions": [
                    {
                        "assumption_set_id": "AS1",
                        "assumption_type": "RAW_MATERIAL_PRICE",
                        "scope": "GLOBAL",
                        "target_id": "*",
                        "multiplier": 0.0,
                    }
                ]
            },
            "multiplier",
        ),
        (
            {
                "assumptions": [
                    {
                        "assumption_set_id": "AS1",
                        "assumption_type": "UNKNOWN_TYPE",
                        "scope": "GLOBAL",
                        "target_id": "*",
                    }
                ]
            },
            "assumption_type",
        ),
        (
            {
                "assumptions": [
                    {
                        "assumption_set_id": "OTHER",
                        "assumption_type": "RAW_MATERIAL_PRICE",
                        "scope": "GLOBAL",
                        "target_id": "*",
                    }
                ]
            },
            "assumption_set_id",
        ),
    ],
)
def test_normalize_blocks_on_registry_violations(overrides: dict[str, Any], field: str) -> None:
    """OTIF 上界 / 乘子下界 / 枚举 / 外键违规一律产生 ``ERROR``（含 ERROR 的行不进返回帧）。"""
    frames, report = normalize_assumption_frames(_payload(**overrides))
    assert report.blocking is True
    assert any(issue.severity == registry.ERROR and issue.field == field for issue in report.issues)
    assert frames["business_assumption_sets"].empty or report.errors


def test_normalize_requires_exactly_one_header() -> None:
    """头表必须恰好一行（零 ERROR 前提下），否则结构性拒绝。"""
    with pytest.raises(AssumptionPayloadError):
        normalize_assumption_frames(_payload(assumption_set=[]))
    with pytest.raises(AssumptionPayloadError):
        normalize_assumption_frames(
            _payload(
                assumption_set=[
                    {
                        "project_id": "P1",
                        "scenario_id": "BASE",
                        "assumption_set_id": "AS1",
                        "name": "假设集一",
                    },
                    {
                        "project_id": "P1",
                        "scenario_id": "BASE",
                        "assumption_set_id": "AS2",
                        "name": "假设集二",
                    },
                ]
            )
        )


def test_normalize_does_not_mask_cell_level_errors() -> None:
    """头表行数异常但存在单元格级 ERROR 时，优先返回校验报告（结构性异常不掩盖 ERROR）。"""
    frames, report = normalize_assumption_frames(
        _payload(
            assumption_set=[
                {
                    "project_id": "P1",
                    "scenario_id": "BASE",
                    "assumption_set_id": "AS1",
                    "name": "假设集一",
                },
                {"project_id": "P1", "scenario_id": "BASE", "assumption_set_id": "AS2"},
            ]
        )
    )
    assert report.blocking is True
    assert any(issue.field == "name" for issue in report.errors)
    assert len(frames["business_assumption_sets"]) == 1


def test_aop_target_from_frame_maps_registered_metrics() -> None:
    frames, _report = normalize_assumption_frames(_payload())
    target = aop_target_from_frame(frames["aop_targets"])
    assert target.revenue_cny == 1000.0
    assert target.otif_ratio == 0.95
    assert target.gross_profit_cny is None
    assert target.working_capital_cny is None


# ---------------------------------------------------------------- 2 版本哈希


def test_hash_is_order_independent_and_value_sensitive() -> None:
    frames, _ = normalize_assumption_frames(_payload())
    hash_a = compute_assumption_set_hash(frames)
    assert len(hash_a) == 64
    assert hash_a == compute_assumption_set_hash(frames)

    reordered = {
        table: frame.iloc[::-1].reset_index(drop=True) for table, frame in frames.items()
    }
    assert compute_assumption_set_hash(reordered) == hash_a

    changed_payload = _payload()
    changed_payload["assumptions"][0]["multiplier"] = 1.4
    changed_frames, _ = normalize_assumption_frames(changed_payload)
    assert compute_assumption_set_hash(changed_frames) != hash_a
    assert HASH_VERSION


# ---------------------------------------------------------------- 3 Q8-A 零破坏持久化


def _schema_snapshot(db_path: Path, *, exclude: tuple[str, ...]) -> dict[str, list[tuple[str, str]]]:
    with sqlite3.connect(db_path) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        ]
        snapshot: dict[str, list[tuple[str, str]]] = {}
        for table in tables:
            if table in exclude:
                continue
            snapshot[table] = [
                (str(row[1]), str(row[2]))
                for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
            ]
        return snapshot


def test_persistence_round_trip_leaves_existing_tables_untouched(tmp_path: Path) -> None:
    """写入假设集只新增独立表；既有表结构逐列不变；读取往返一致。"""
    db_path = tmp_path / "project.sqlite"
    engine = init_project_db(db_path)
    engine.dispose()

    with sqlite3.connect(db_path) as conn:
        existing = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert set(NEW_ORM_TABLES) <= existing
    assert existing - set(NEW_ORM_TABLES), "夹具库应包含既有表"

    before = _schema_snapshot(db_path, exclude=NEW_ORM_TABLES)
    frames, _ = normalize_assumption_frames(_payload())
    saved = save_business_assumption_set(db_path, "P1", "BASE", "AS1", frames=frames)
    assert saved["assumptions"] == 2
    assert saved["aop_targets"] == 2
    after = _schema_snapshot(db_path, exclude=NEW_ORM_TABLES)
    assert after == before

    loaded = load_business_assumption_set(db_path, "P1", "BASE", "AS1")
    assert loaded is not None
    assert loaded["business_assumption_sets"].to_dict(orient="records") == (
        frames["business_assumption_sets"].to_dict(orient="records")
    )
    assert loaded["business_assumptions"].to_dict(orient="records") == (
        frames["business_assumptions"].to_dict(orient="records")
    )
    assert loaded["aop_targets"].to_dict(orient="records") == (
        frames["aop_targets"].to_dict(orient="records")
    )
    assert load_business_assumption_set(db_path, "P1", "BASE", "AS-404") is None


def _full_payload() -> dict[str, Any]:
    """4.2-3 全类型载荷（明细乘子 + 站点取舍 + 运行口径参数 + AOP 目标）。"""
    payload = _payload()
    payload["assumptions"] = [
        *payload["assumptions"],
        {
            "assumption_set_id": "AS1",
            "assumption_type": "DEMAND_CHANGE",
            "scope": "GLOBAL",
            "target_id": "*",
            "multiplier": 1.2,
        },
        {
            "assumption_set_id": "AS1",
            "assumption_type": "TARIFF_RATE",
            "scope": "GLOBAL",
            "target_id": "*",
            "multiplier": 1.05,
        },
    ]
    payload["site_states"] = [
        {
            "assumption_set_id": "AS1",
            "site_id": "DC_02",
            "inclusion_type": "CONSIDER",
            "initially_open": False,
            "note": "二期候选",
        }
    ]
    payload["run_params"] = [
        {"assumption_set_id": "AS1", "wacc_annual_rate": 0.08, "objective_mode": "MAX_PROFIT"}
    ]
    return payload


def test_persistence_round_trip_with_all_ledger_tables(tmp_path: Path) -> None:
    """4.2-3 五表整集覆盖写 + 往返一致；既有表结构逐列不变（Q8-A 只增不改）。"""
    db_path = tmp_path / "project.sqlite"
    engine = init_project_db(db_path)
    engine.dispose()
    before = _schema_snapshot(db_path, exclude=NEW_ORM_TABLES)

    frames, report = normalize_assumption_frames(_full_payload())
    assert report.blocking is False
    saved = save_business_assumption_set(db_path, "P1", "BASE", "AS1", frames=frames)
    assert saved["assumptions"] == 4
    assert saved["aop_targets"] == 2
    assert saved["site_states"] == 1
    assert saved["run_params"] == 1

    after = _schema_snapshot(db_path, exclude=NEW_ORM_TABLES)
    assert after == before

    loaded = load_business_assumption_set(db_path, "P1", "BASE", "AS1")
    assert loaded is not None
    for table in NEW_TABLES:
        assert loaded[table].to_dict(orient="records") == frames[table].to_dict(orient="records"), table

    # 版本哈希覆盖全部五表：站点取舍变化 → 哈希变化（确认后改动会被 DATA_CHANGED 拦住）
    hash_before = compute_assumption_set_hash(loaded)
    changed = _full_payload()
    changed["site_states"][0]["inclusion_type"] = "EXCLUDE"
    changed_frames, _ = normalize_assumption_frames(changed)
    assert compute_assumption_set_hash(changed_frames) != hash_before


def test_normalize_blocks_on_type_scope_mismatch() -> None:
    """类型 ↔ 作用域错配由 registry 条件规则在确认前拦下（门禁侧 fail-closed）。"""
    frames, report = normalize_assumption_frames(
        _payload(
            assumptions=[
                {
                    "assumption_set_id": "AS1",
                    "assumption_type": "TARIFF_RATE",
                    "scope": "BY_RAW_SKU",
                    "target_id": "RM-01",
                    "multiplier": 1.1,
                }
            ]
        )
    )
    assert report.blocking is True
    assert any(
        issue.severity == registry.ERROR and issue.field == "scope" for issue in report.issues
    )


def test_save_rejects_scope_mismatch(tmp_path: Path) -> None:
    """载荷作用域与请求不一致时 fail-closed（不静默写入别的工程 / 情景）。"""
    db_path = tmp_path / "project.sqlite"
    frames, _ = normalize_assumption_frames(_payload())
    with pytest.raises(ValueError):
        save_business_assumption_set(db_path, "OTHER", "BASE", "AS1", frames=frames)


# ---------------------------------------------------------------- 4 确认门禁


def test_gate_requires_confirmation_and_detects_post_confirm_change(tmp_path: Path) -> None:
    db_path = tmp_path / "project.sqlite"
    frames, _ = normalize_assumption_frames(_payload())
    save_business_assumption_set(db_path, "P1", "BASE", "AS1", frames=frames)

    pending = evaluate_assumption_gate(db_path, "P1", "BASE", "AS1")
    assert pending.passed is False
    assert pending.reason_code == REASON_NOT_CONFIRMED
    assert pending.status_code == 409
    assert pending.assumption_set_confirmed is False

    confirmed = confirm_assumption_set(db_path, "P1", "BASE", "AS1")
    assert confirmed.passed is True
    assert confirmed.reason_code == REASON_OK
    assert confirmed.status_code == 200

    ready = evaluate_assumption_gate(db_path, "P1", "BASE", "AS1")
    assert ready.passed is True
    assert ready.version_hash == confirmed.version_hash

    changed_payload = _payload()
    changed_payload["assumptions"][0]["multiplier"] = 1.4
    changed_frames, _ = normalize_assumption_frames(changed_payload)
    save_business_assumption_set(db_path, "P1", "BASE", "AS1", frames=changed_frames)

    stale = evaluate_assumption_gate(db_path, "P1", "BASE", "AS1")
    assert stale.passed is False
    assert stale.reason_code == REASON_DATA_CHANGED
    assert stale.status_code == 409
    assert stale.confirmed_version_hash == confirmed.version_hash
    assert stale.version_hash != confirmed.version_hash

    with pytest.raises(KeyError):
        evaluate_assumption_gate(db_path, "P1", "BASE", "AS-404")
    with pytest.raises(KeyError):
        load_assumption_frames(db_path, "P1", "BASE", "AS-404")


def test_confirm_refuses_when_validation_has_errors(tmp_path: Path) -> None:
    """存在 ``ERROR`` 时拒绝确认且不写确认记录。"""
    db_path = tmp_path / "project.sqlite"
    frames, _ = normalize_assumption_frames(_payload())
    save_business_assumption_set(db_path, "P1", "BASE", "AS1", frames=frames)

    # 直接写库绕过载荷校验，模拟「库内数据被判 ERROR」的场景
    import sqlalchemy as sa

    from engine.storage.repository import _to_sqlalchemy_url

    url, _ = _to_sqlalchemy_url(db_path)
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text("UPDATE aop_targets SET target_value = 1.5 WHERE metric = 'otif_ratio'")
            )
    finally:
        engine.dispose()

    decision = confirm_assumption_set(db_path, "P1", "BASE", "AS1")
    assert decision.passed is False
    assert decision.reason_code == REASON_VALIDATION_ERROR
    assert decision.status_code == 422
    assert get_assumption_set_confirmation(db_path, "P1", "BASE", "AS1") is None


def test_gate_has_no_bypass_parameters() -> None:
    """门禁入口不得存在任何强制绕过 / 跳过参数（口径级守护）。"""
    forbidden = {"force", "skip", "skip_gate", "bypass", "ignore_confirmation", "allow_unconfirmed"}
    from web.api.routers import headless as headless_router

    for func in (
        evaluate_assumption_gate,
        confirm_assumption_set,
        headless_router.assumption_put_body,
        headless_router.assumption_confirm_body,
        headless_router.assumption_gap_body_stateful,
        headless_router.assumption_gap_body_stateless,
    ):
        params = set(inspect.signature(func).parameters)
        assert not params & forbidden, f"{func.__name__} 出现疑似绕过参数：{params & forbidden}"


# ---------------------------------------------------------------- 5 原料价格 overlay


def _bundle() -> SimpleNamespace:
    return SimpleNamespace(
        supply_edges=pd.DataFrame(
            {
                "factory_id": ["F1", "F1"],
                "raw_sku_id": ["RM-01", "RM-02"],
                "unit_cost_cny": [10.0, 20.0],
            }
        ),
        supplier_catalog=pd.DataFrame(
            {
                "supplier_id": ["S1", "S2"],
                "raw_sku_id": ["RM-01", "RM-02"],
                "unit_cost_cny": [10.0, 20.0],
            }
        ),
    )


_CONFIG = SimpleNamespace(start_date=None, period_days=7)


def test_overlay_zero_change_when_absent_or_identity() -> None:
    """未传或全部为 1.0 → 不写任何覆盖帧、不校验底表（基线输入逐字节不变）。"""
    bundle = _bundle()
    for variant in (
        None,
        {},
        {"variant_id": "v0"},
        {"raw_material_price_multiplier": 1.0},
        {"raw_material_price_multipliers": {"RM-01": 1.0}},
    ):
        resolved, applied = apply_variant_overlay(bundle, None, variant, config=_CONFIG)
        assert "supply_edges" not in resolved
        assert "supplier_catalog" not in resolved
        assert not {key for key in applied if key.startswith("raw_material_price")}
    assert bundle.supply_edges["unit_cost_cny"].tolist() == [10.0, 20.0]
    assert bundle.supplier_catalog["unit_cost_cny"].tolist() == [10.0, 20.0]


def test_overlay_scales_both_procurement_tables() -> None:
    bundle = _bundle()
    resolved, applied = apply_variant_overlay(
        bundle,
        None,
        {"raw_material_price_multiplier": 1.1, "raw_material_price_multipliers": {"RM-02": 1.5}},
        config=_CONFIG,
    )
    assert applied["raw_material_price_multiplier"] == 1.1
    assert applied["raw_material_price_multipliers"] == {"RM-02": 1.5}
    assert resolved["supply_edges"]["unit_cost_cny"].tolist() == [11.0, 33.0]
    assert resolved["supplier_catalog"]["unit_cost_cny"].tolist() == [11.0, 33.0]
    # 基础 bundle 不被原地修改
    assert bundle.supply_edges["unit_cost_cny"].tolist() == [10.0, 20.0]
    assert bundle.supplier_catalog["unit_cost_cny"].tolist() == [10.0, 20.0]
    assert set(RAW_PRICE_TABLES) == {"supply_edges", "supplier_catalog"}
    assert "raw_material_price_multiplier" in VARIANT_FIELDS
    assert "raw_material_price_multipliers" in VARIANT_FIELDS


@pytest.mark.parametrize(
    "variant",
    [
        {"raw_material_price_multiplier": 0},
        {"raw_material_price_multiplier": -1.0},
        {"raw_material_price_multiplier": float("inf")},
        {"raw_material_price_multiplier": float("nan")},
        {"raw_material_price_multiplier": True},
        {"raw_material_price_multipliers": {"RM-01": 0.0}},
        {"raw_material_price_multipliers": {"RM-99": 1.2}},
        {"raw_material_price_multipliers": ["RM-01"]},
    ],
)
def test_overlay_fail_closed_on_invalid_input(variant: dict[str, Any]) -> None:
    with pytest.raises(InputMaterializeError):
        apply_variant_overlay(_bundle(), None, variant, config=_CONFIG)


def test_overlay_fail_closed_when_procurement_tables_missing() -> None:
    empty = SimpleNamespace(supply_edges=pd.DataFrame(), supplier_catalog=pd.DataFrame())
    with pytest.raises(InputMaterializeError):
        apply_variant_overlay(empty, None, {"raw_material_price_multiplier": 1.2}, config=_CONFIG)

    missing_column = SimpleNamespace(
        supply_edges=pd.DataFrame({"factory_id": ["F1"], "raw_sku_id": ["RM-01"]}),
        supplier_catalog=_bundle().supplier_catalog,
    )
    with pytest.raises(InputMaterializeError):
        apply_variant_overlay(
            missing_column, None, {"raw_material_price_multiplier": 1.2}, config=_CONFIG
        )


def test_overlay_applies_with_only_supply_edges_present() -> None:
    """精简制造输入：只有 ``supply_edges`` 非空也应生效（``supplier_catalog`` 可缺省）。"""
    full = _bundle()
    bundle = SimpleNamespace(supply_edges=full.supply_edges, supplier_catalog=pd.DataFrame())
    resolved, applied = apply_variant_overlay(
        bundle,
        None,
        {
            "raw_material_price_multiplier": 1.2,
            "raw_material_price_multipliers": {"RM-02": 1.5},
        },
        config=_CONFIG,
    )
    assert resolved["supply_edges"]["unit_cost_cny"].tolist() == [12.0, 36.0]
    assert "supplier_catalog" not in resolved
    assert applied["raw_material_price_multiplier"] == 1.2
    assert applied["raw_material_price_multipliers"] == {"RM-02": 1.5}
    assert bundle.supply_edges["unit_cost_cny"].tolist() == [10.0, 20.0]


def test_overlay_applies_with_only_supplier_catalog_present() -> None:
    """纯分销输入：只有 ``supplier_catalog`` 非空也应生效（``supply_edges`` 可缺省）。"""
    full = _bundle()
    bundle = SimpleNamespace(supply_edges=pd.DataFrame(), supplier_catalog=full.supplier_catalog)
    resolved, applied = apply_variant_overlay(
        bundle,
        None,
        {
            "raw_material_price_multiplier": 1.2,
            "raw_material_price_multipliers": {"RM-02": 1.5},
        },
        config=_CONFIG,
    )
    assert resolved["supplier_catalog"]["unit_cost_cny"].tolist() == [12.0, 36.0]
    assert "supply_edges" not in resolved
    assert applied["raw_material_price_multiplier"] == 1.2
    assert applied["raw_material_price_multipliers"] == {"RM-02": 1.5}
    assert bundle.supplier_catalog["unit_cost_cny"].tolist() == [10.0, 20.0]


def test_overlay_fail_closed_when_both_procurement_tables_absent() -> None:
    """两张采购底表皆缺失或为空 → fail-closed（不静默空转）。"""
    for bundle in (
        SimpleNamespace(supply_edges=pd.DataFrame(), supplier_catalog=pd.DataFrame()),
        SimpleNamespace(supply_edges=None, supplier_catalog=None),
        SimpleNamespace(),
    ):
        with pytest.raises(InputMaterializeError):
            apply_variant_overlay(
                bundle, None, {"raw_material_price_multiplier": 1.2}, config=_CONFIG
            )
        # 仅按物料乘子、底表全空同样 fail-closed
        with pytest.raises(InputMaterializeError):
            apply_variant_overlay(
                bundle, None, {"raw_material_price_multipliers": {"RM-01": 1.2}}, config=_CONFIG
            )
