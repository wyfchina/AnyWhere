"""NO-First Phase 2 / 2.0-a：库存策略配置四表补登记字段级规则的验收。

覆盖范围：
- 四表已登记进规范字段模型，字段集合与仓储层加载列（``_POLICY_*_COLUMNS``）逐列一致；
- 字段级规则由统一校验服务执行：必填、类型、枚举、范围、重复键；
- 枚举唯一来源为 ``engine/schema_registry.py``；
- 登记不改变首期批准范围（``APPROVED_TABLE_NAMES`` 不含四表）。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from engine import schema_registry as registry
from engine.storage.repository import (
    _POLICY_ASSIGNMENT_COLUMNS,
    _POLICY_EXTENSION_COLUMNS,
    _POLICY_FLOOR_COLUMNS,
    _POLICY_TEMPLATE_COLUMNS,
)
from engine.validation_service import InputValidationReport, validate_frame

TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "inventory_policy_templates": _POLICY_TEMPLATE_COLUMNS,
    "inventory_policy_assignments": _POLICY_ASSIGNMENT_COLUMNS,
    "inventory_policy_extensions": _POLICY_EXTENSION_COLUMNS,
    "inventory_policy_floors": _POLICY_FLOOR_COLUMNS,
}


def _row(table: str, **values: Any) -> dict[str, Any]:
    row: dict[str, Any] = {name: None for name in TABLE_COLUMNS[table]}
    row.update(values)
    return row


def _codes(report: InputValidationReport) -> list[tuple[str, str | None, str]]:
    return [(issue.code, issue.field, issue.severity) for issue in report.issues]


def _extension(**overrides: Any) -> dict[str, Any]:
    """一条「旧版迁移」形态的扩展行（与真实旧库一致）。"""
    base = _row(
        "inventory_policy_extensions",
        facility_id="DC_EAST",
        sku_id="SKU_FG_1",
        policy_source="inherited",
        reorder_point_source="migrated",
        safety_stock=0.0,
        safety_stock_source="migrated_unconfirmed",
        order_qty_source="derived",
        template_code="",
        notes="",
    )
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 登记本身：字段集合、主键、枚举来源、批准范围
# ---------------------------------------------------------------------------
def test_four_tables_registered_and_columns_match_loader() -> None:
    assert registry.POLICY_CONFIG_TABLE_NAMES == tuple(TABLE_COLUMNS)
    for name, columns in TABLE_COLUMNS.items():
        assert registry.has_table(name), name
        rule = registry.get_table(name)
        assert tuple(f.name for f in rule.fields) == tuple(columns), name
        assert rule.key_fields == tuple(f.name for f in rule.fields if f.key), name
        assert rule.cross_field_rules == (), name
        assert rule.conditional_rules == (), name
        assert all(f.references is None for f in rule.fields), name


def test_enums_reference_registry_constants_only() -> None:
    expected = {
        ("inventory_policy_templates", "policy_type"): registry.INVENTORY_POLICY_TYPES,
        ("inventory_policy_templates", "review_mode"): registry.INVENTORY_REVIEW_MODES,
        ("inventory_policy_assignments", "scope"): registry.INVENTORY_ASSIGNMENT_SCOPES,
        ("inventory_policy_assignments", "source"): registry.INVENTORY_VALUE_SOURCES,
        ("inventory_policy_extensions", "policy_type"): registry.INVENTORY_POLICY_TYPES,
        ("inventory_policy_extensions", "policy_source"): registry.INVENTORY_VALUE_SOURCES,
        ("inventory_policy_extensions", "reorder_point_source"): registry.INVENTORY_VALUE_SOURCES,
        ("inventory_policy_extensions", "safety_stock_source"): registry.INVENTORY_VALUE_SOURCES,
        ("inventory_policy_extensions", "order_qty_source"): registry.INVENTORY_VALUE_SOURCES,
        ("inventory_policy_floors", "source"): registry.INVENTORY_VALUE_SOURCES,
    }
    for (table, field), enum in expected.items():
        assert registry.get_field(table, field).enum == enum, (table, field)


def test_registration_does_not_change_approved_scope() -> None:
    assert set(registry.APPROVED_TABLE_NAMES) == {
        "sites",
        "products",
        "transport_lanes",
        "inventory_policies",
        "demand_orders",
    }
    for name in registry.POLICY_CONFIG_TABLE_NAMES:
        assert name not in registry.APPROVED_TABLE_NAMES


# ---------------------------------------------------------------------------
# 字段级规则执行：扩展行
# ---------------------------------------------------------------------------
def test_migrated_extension_row_passes_without_issue() -> None:
    report = validate_frame("inventory_policy_extensions", pd.DataFrame([_extension()]))
    assert report.issues == []
    assert report.blocking is False


def test_extension_required_key_fields() -> None:
    report = validate_frame(
        "inventory_policy_extensions",
        pd.DataFrame([_extension(facility_id=None, sku_id="")]),
    )
    assert ("E_REQUIRED", "facility_id", "ERROR") in _codes(report)
    assert ("E_REQUIRED", "sku_id", "ERROR") in _codes(report)


def test_extension_enum_and_range_and_type() -> None:
    report = validate_frame(
        "inventory_policy_extensions",
        pd.DataFrame(
            [
                _extension(policy_type="min_max"),
                _extension(reorder_point=-1.0),
                _extension(review_period_days="每周"),
                _extension(safety_stock_source="unknown_source"),
            ]
        ),
    )
    codes = _codes(report)
    assert ("E_ENUM", "policy_type", "ERROR") in codes
    assert ("E_RANGE", "reorder_point", "ERROR") in codes
    assert ("E_TYPE", "review_period_days", "ERROR") in codes
    assert ("E_ENUM", "safety_stock_source", "ERROR") in codes


def test_extension_duplicate_key_is_rejected() -> None:
    report = validate_frame(
        "inventory_policy_extensions",
        pd.DataFrame([_extension(), _extension(safety_stock=5.0)]),
    )
    assert ("E_DUPLICATE_KEY", "facility_id", "ERROR") in _codes(report)


# ---------------------------------------------------------------------------
# 字段级规则执行：模板、分配、保底
# ---------------------------------------------------------------------------
def test_template_version_and_bool_rules() -> None:
    ok = _row(
        "inventory_policy_templates",
        template_code="TPL_SS",
        version=1,
        is_current=True,
        policy_type="ss",
        reorder_point=10.0,
        order_up_to_S=30.0,
    )
    assert validate_frame("inventory_policy_templates", pd.DataFrame([ok])).issues == []

    report = validate_frame(
        "inventory_policy_templates",
        pd.DataFrame(
            [
                _row("inventory_policy_templates", template_code="TPL_SS", version=0, is_current=True),
                _row("inventory_policy_templates", template_code="TPL_SS", version=1, is_current="是"),
            ]
        ),
    )
    codes = _codes(report)
    assert ("E_RANGE", "version", "ERROR") in codes
    assert ("E_TYPE", "is_current", "ERROR") in codes


def test_assignment_scope_enum_and_empty_facility_allowed() -> None:
    ok = _row(
        "inventory_policy_assignments",
        scope="global_default",
        facility_id="",
        enabled=False,
        source="user_entered",
        notes="",
    )
    assert validate_frame("inventory_policy_assignments", pd.DataFrame([ok])).issues == []

    report = validate_frame(
        "inventory_policy_assignments",
        pd.DataFrame(
            [
                _row("inventory_policy_assignments", scope="global", facility_id="", enabled=False, source="user_entered"),
                _row("inventory_policy_assignments", scope="site_default", facility_id="DC_EAST", enabled=False, source="user_entered", order_qty=-3.0),
            ]
        ),
    )
    codes = _codes(report)
    assert ("E_ENUM", "scope", "ERROR") in codes
    assert ("E_RANGE", "order_qty", "ERROR") in codes


def test_floor_rules() -> None:
    ok = _row(
        "inventory_policy_floors",
        facility_id="PLT_01",
        sku_id="RM_01",
        min_stock_floor=120.0,
        source="user_entered",
        notes="",
    )
    assert validate_frame("inventory_policy_floors", pd.DataFrame([ok])).issues == []

    report = validate_frame(
        "inventory_policy_floors",
        pd.DataFrame(
            [
                _row("inventory_policy_floors", facility_id="PLT_01", sku_id="RM_01", min_stock_floor=-5.0, source="system"),
                _row("inventory_policy_floors", facility_id="PLT_01", min_stock_floor=1.0, source="user_entered"),
            ]
        ),
    )
    codes = _codes(report)
    assert ("E_RANGE", "min_stock_floor", "ERROR") in codes
    assert ("E_ENUM", "source", "ERROR") in codes
    assert ("E_REQUIRED", "sku_id", "ERROR") in codes
