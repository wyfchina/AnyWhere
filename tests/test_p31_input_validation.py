"""P3.1 验收：规范字段模型 + 统一校验服务。

覆盖范围（与已确认决策一致）：
- Q1-A 首期六类实体中的五张表 + 情景参数对象；Q2-A 的 S&OP 四表不纳入首期；
- 规则唯一定义来源为 ``engine/schema_registry``，校验器与 Pydantic 契约只执行/派生；
- 阻断语义：``ERROR`` 阻断保存/确认/运行，``WARNING`` 不阻断但留痕，``INFO`` 仅提示；
- 首期主键/唯一键冲突整批拒绝；
- 统一报告形状 ``{table,row_id,field,severity,code,message,hint}`` + 提交行号定位。
"""

from __future__ import annotations

import copy
import os
import shutil
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from engine import schema_registry as reg
from engine.contracts import ProductRecord, SiteRecord
from engine.scenario_loader import EventSpec, FacilityExpenseSpec, InventoryScaleRule, ScenarioOverlay
from engine.storage.repository import get_locally_edited_tables, load_bundle_from_db, sync_case_to_db
from engine.validation_service import (
    coerce_rows,
    rebase_table_issues,
    validate_bundle,
    validate_frame,
    validate_scenario_overlay,
    validate_value,
)
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT_DIR / "cases"

SITE_OK = {
    "site_id": "DC_BJ",
    "site_name": "北京分拨仓",
    "site_type": "DC",
    "latitude": 39.9,
    "longitude": 116.4,
    "timezone": "Asia/Shanghai",
    "open_hours_json": '{"receiving": ["08:00-18:00"]}',
    "dock_gates_count": 6,
}
PRODUCT_OK = {
    "sku_id": "SKU_1",
    "sku_name": "光伏组件",
    "product_family": "PV",
    "base_unit": "pcs",
    "unit_weight_kg": 18.5,
    "unit_volume_m3": 0.05,
    "units_per_pallet": 30,
    "unit_value": 120.0,
}
LANE_OK = {
    "lane_id": "LN_1",
    "origin_site_id": "DC_BJ",
    "dest_site_id": "DC_BJ",
    "transport_mode": "FTL",
    "vehicle_type": "40HQ",
    "rate_type": "PER_KG_WITH_MIN",
    "distance_km": 1200.0,
    "capacity_weight_kg": 20000.0,
    "capacity_volume_m3": 60.0,
    "capacity_pallets": 20.0,
    "min_charge_cny": 800.0,
    "fixed_trip_cost_cny": 0.0,
    "rate_per_km_cny": 3.5,
    "rate_per_kg_cny": 0.4,
    "transit_hours": 30.0,
    "cutoff_time_hhmm": "17:00",
}
POLICY_OK = {
    "facility_id": "DC_BJ",
    "sku_id": "SKU_1",
    "initial_on_hand": 100.0,
    "safety_stock_s": 40.0,
    "target_max_S": 200.0,
    "annual_holding_rate": 0.18,
    "stockout_penalty_cny_per_unit": 25.0,
}
ORDER_OK = {
    "trace_id": "TR_1",
    "customer_id": "DC_BJ",
    "sku_id": "SKU_1",
    "order_qty": 120.0,
    "order_created_at": "2026-01-05T09:00:00+08:00",
    "customer_due_at": "2026-01-12T18:00:00+08:00",
}


def _frames(**overrides: pd.DataFrame) -> dict[str, pd.DataFrame]:
    frames = {
        "sites": pd.DataFrame([SITE_OK]),
        "products": pd.DataFrame([PRODUCT_OK]),
        "transport_lanes": pd.DataFrame([LANE_OK]),
        "inventory_policies": pd.DataFrame([POLICY_OK]),
        "demand_orders": pd.DataFrame([ORDER_OK]),
    }
    frames.update(overrides)
    return frames


def _codes(report) -> list[str]:
    return [i.code for i in report.issues]


# ---------------------------------------------------------------------------
# 1. 规范字段模型：覆盖范围与元数据
# ---------------------------------------------------------------------------
def test_registry_covers_approved_scope_only() -> None:
    """首期只覆盖 Q1-A 批准的实体；S&OP 表中仅产线班次阶梯已按 Q8-A 登记字段模型。"""
    assert set(reg.APPROVED_TABLE_NAMES) == {
        "sites",
        "products",
        "transport_lanes",
        "inventory_policies",
        "demand_orders",
    }
    for sop_table in (
        "warehouse_capacities",
        "transport_capacity_pools",
        "monthly_demand_plan",
    ):
        assert sop_table in reg.DEFERRED_ENTITIES
        assert not reg.has_table(sop_table)

    # Q8-A 迁移：产线班次阶梯已登记规范字段模型，主键为（产线, 期间）
    assert reg.has_table("production_shift_tiers")
    assert not reg.is_deferred("production_shift_tiers")
    assert reg.get_table("production_shift_tiers").key_fields == ("line_id", "period_id")
    tier_cols = {c["name"]: c for c in reg.describe_table("production_shift_tiers")}
    assert tier_cols["season_code"]["enum"] == ["PEAK", "NORMAL", "LOW", "NEW_PRODUCT"]
    assert tier_cols["calibration_source"]["enum"] == ["MEASURED", "BLENDED", "DEFAULT"]
    assert tier_cols["representative_weeks"]["nullable"] is True

    assert reg.get_table("scenario_overlay").kind == "object"
    assert reg.has_table("scenario_overlay.event_spec")

    cols = {c["name"]: c for c in reg.describe_table("sites")}
    assert cols["site_id"]["key"] is True
    assert cols["site_type"]["enum"] == ["SUPPLIER", "FACTORY", "DC", "CROSS_DOCK", "CUSTOMER"]
    assert cols["latitude"]["constraints"]["ge"] == -90.0
    # 兼容既有接口的三个键必须保留
    for col in cols.values():
        assert {"name", "type", "nullable"}.issubset(col)
        assert col["in_registry"] is True

    meta = reg.describe_table_meta("inventory_policies")
    assert meta["key_fields"] == ["facility_id", "sku_id"]
    assert meta["cross_field_rules"][0]["code"] == "E_CROSS_FIELD"


def test_products_positive_constraints_follow_data_dictionary() -> None:
    """产品重量/体积/托盘系数按 data-dictionary §2.2 收紧为 >0。"""
    for field_name in ("unit_weight_kg", "unit_volume_m3", "units_per_pallet"):
        rule = reg.get_field("products", field_name)
        assert rule is not None and rule.gt == 0.0


# ---------------------------------------------------------------------------
# 2. 字段级规则与稳定错误码
# ---------------------------------------------------------------------------
def test_field_rules_produce_stable_codes() -> None:
    rows = [
        {**LANE_OK, "lane_id": "LN_REQ", "vehicle_type": ""},  # 必填为空
        {**LANE_OK, "lane_id": "LN_ENUM", "transport_mode": "SHIP"},  # 枚举
        {**LANE_OK, "lane_id": "LN_RANGE", "distance_km": -5},  # 范围
        {**LANE_OK, "lane_id": "LN_FMT", "cutoff_time_hhmm": "25:00"},  # 格式
        {**LANE_OK, "lane_id": "LN_TYPE", "distance_km": "abc"},  # 类型
    ]
    _, report = coerce_rows("transport_lanes", rows)
    by_field = {(i.row_index, i.field): i.code for i in report.errors}
    assert by_field[(0, "vehicle_type")] == "E_REQUIRED"
    assert by_field[(1, "transport_mode")] == "E_ENUM"
    assert by_field[(2, "distance_km")] == "E_RANGE"
    assert by_field[(3, "cutoff_time_hhmm")] == "E_FORMAT"
    assert by_field[(4, "distance_km")] == "E_TYPE"
    assert report.blocking is True
    assert report.counts()["ERROR"] == 5

    issue = report.errors[0]
    assert set(issue.to_dict()) == {
        "table",
        "row_id",
        "field",
        "severity",
        "code",
        "message",
        "hint",
        "row_index",
    }


def test_unknown_columns_are_info_and_aggregated_per_column() -> None:
    rows = [{**SITE_OK, "site_id": f"DC_{i}", "legacy_col": "x"} for i in range(5)]
    _, report = coerce_rows("sites", rows)
    infos = report.infos
    assert len(infos) == 1  # 按列聚合，不逐行刷屏
    assert infos[0].code == "I_UNKNOWN_FIELD"
    assert infos[0].severity == reg.INFO
    assert report.blocking is False


# ---------------------------------------------------------------------------
# 3. 主键冲突整批拒绝 / 跨字段 / 条件规则 / 外键
# ---------------------------------------------------------------------------
def test_duplicate_key_rejects_whole_batch() -> None:
    rows = [dict(LANE_OK), {**LANE_OK, "distance_km": 999.0}]
    _, report = coerce_rows("transport_lanes", rows)
    dup = [i for i in report.errors if i.code == "E_DUPLICATE_KEY"]
    assert len(dup) == 1
    assert dup[0].row_index == 1  # 定位到后出现的冲突行
    assert "整批拒绝" in dup[0].message
    assert report.blocking is True


def test_cross_field_rules_block() -> None:
    _, policy_report = coerce_rows("inventory_policies", [{**POLICY_OK, "target_max_S": 10.0}])
    assert _codes(policy_report) == ["E_CROSS_FIELD"]
    assert policy_report.blocking is True

    _, order_report = coerce_rows(
        "demand_orders",
        [{**ORDER_OK, "customer_due_at": "2026-01-01T00:00:00+08:00"}],
    )
    assert _codes(order_report) == ["E_CROSS_FIELD"]
    assert order_report.blocking is True


def test_ftl_zero_capacity_is_blocking_error() -> None:
    """FTL 零载重已由 WARNING 升级为 ERROR（2026-12-20 决策），阻断保存/确认/运行。"""
    rule = reg.get_table("transport_lanes").conditional_rules[0]
    assert rule.when_field == "transport_mode" and rule.when_equals == "FTL"
    assert rule.severity == reg.ERROR

    df, report = coerce_rows("transport_lanes", [{**LANE_OK, "capacity_weight_kg": 0.0}])
    assert _codes(report) == ["E_CONDITIONAL"]
    assert report.errors and not report.warnings
    assert report.blocking is True  # ERROR 阻断保存
    assert df.empty  # 含 ERROR 的行不进入规范化结果


def test_timezone_requires_iana_identifier() -> None:
    """timezone 接入 IANA 校验：非法标识产出稳定错误码 E_TIMEZONE 并阻断。"""
    field = reg.get_field("sites", "timezone")
    assert field is not None and field.validator == "iana_timezone"
    assert reg.ERROR_CODES["E_TIMEZONE"].default_severity == reg.ERROR

    ok_df, ok_report = coerce_rows(
        "sites",
        [
            {**SITE_OK, "site_id": "S_TZ1", "timezone": "Asia/Shanghai"},
            {**SITE_OK, "site_id": "S_TZ2", "timezone": "UTC"},
            {**SITE_OK, "site_id": "S_TZ3", "timezone": "  Asia/Shanghai  "},  # 首尾空白先被规范化
        ],
    )
    assert ok_report.blocking is False
    assert list(ok_df["timezone"]) == ["Asia/Shanghai", "UTC", "Asia/Shanghai"]

    bad_rows = [
        {**SITE_OK, "site_id": "S_BAD1", "timezone": "CST"},
        {**SITE_OK, "site_id": "S_BAD2", "timezone": "asia/shanghai"},  # IANA 标识区分大小写
        {**SITE_OK, "site_id": "S_BAD3", "timezone": "Asia/Beijing"},
        {**SITE_OK, "site_id": "S_BAD4", "timezone": "UTC+8"},
    ]
    bad_df, bad_report = coerce_rows("sites", bad_rows)
    assert bad_df.empty  # 含 ERROR 的行整批不进入规范化结果
    assert [i.code for i in bad_report.errors] == ["E_TIMEZONE"] * 4
    assert all(i.field == "timezone" for i in bad_report.errors)
    assert [i.row_index for i in bad_report.errors] == [0, 1, 2, 3]
    assert bad_report.blocking is True

    # 契约层只执行同一规则，不维护第二份定义
    with pytest.raises(ValueError):
        SiteRecord(**{**SITE_OK, "timezone": "CST"})
    assert SiteRecord(**{**SITE_OK, "timezone": "Asia/Shanghai"}).timezone == "Asia/Shanghai"


def test_foreign_keys_and_bundle_level_validation() -> None:
    frames = _frames(transport_lanes=pd.DataFrame([{**LANE_OK, "origin_site_id": "GHOST"}]))
    report = validate_bundle(frames)
    fk = [i for i in report.errors if i.code == "E_FK_NOT_FOUND"]
    assert len(fk) == 1
    assert fk[0].field == "origin_site_id"
    assert fk[0].row_index == 0
    assert report.blocking is True

    assert validate_bundle(_frames()).blocking is False


# ---------------------------------------------------------------------------
# 4. 情景参数对象与嵌套项
# ---------------------------------------------------------------------------
def test_scenario_overlay_validation() -> None:
    ok_payload = {
        "scenario_id": "SC_1",
        "events": [
            {
                "event_id": "E1",
                "name": "产线停机",
                "event_type": "FacilityStateChange",
                "target_kind": "Facility",
                "target_object": "PLT_SH",
            }
        ],
    }
    assert validate_scenario_overlay(ok_payload).blocking is False

    bad_payload = {
        "scenario_id": "SC_1",
        "events": [
            {
                "event_id": "E1",
                "name": "产线停机",
                "event_type": "Explosion",  # 枚举
                "target_kind": "Facility",
                "target_object": "PLT_SH",
                "probability": 1.5,  # 范围
            },
            {"event_id": "E2", "name": "缺类型", "target_kind": "Facility", "target_object": "PLT_SH"},
        ],
    }
    report = validate_scenario_overlay(bad_payload)
    codes = _codes(report)
    assert "E_ENUM" in codes and "E_RANGE" in codes and "E_REQUIRED" in codes
    assert any(i.row_id == "events[1]" for i in report.errors)
    assert report.blocking is True


# ---------------------------------------------------------------------------
# 5. 行号映射：跨表问题必须定位回用户提交的行
# ---------------------------------------------------------------------------
def test_rebase_maps_frame_rows_back_to_submitted_rows() -> None:
    rows = [
        {**LANE_OK, "lane_id": "LN_BAD", "transport_mode": ""},  # 提交行 0：ERROR，被丢弃
        {**LANE_OK, "lane_id": "LN_2", "origin_site_id": "GHOST"},  # 提交行 1：外键问题
        {**LANE_OK, "lane_id": "LN_DUP"},
        {**LANE_OK, "lane_id": "LN_DUP"},  # 提交行 3：主键重复
    ]
    df, row_report = coerce_rows("transport_lanes", rows)
    assert row_report.row_index_map == [1, 2, 3]

    frame_report = validate_frame("transport_lanes", df, context={"sites": pd.DataFrame([SITE_OK])})
    assert [i.row_index for i in frame_report.errors if i.code == "E_FK_NOT_FOUND"] == [0]

    rebased = rebase_table_issues(
        frame_report,
        table_name="transport_lanes",
        row_index_map=row_report.row_index_map,
        drop_codes=("E_DUPLICATE_KEY",),
    )
    assert [i.row_index for i in rebased.errors if i.code == "E_FK_NOT_FOUND"] == [1]
    assert [i for i in rebased.errors if i.code == "E_DUPLICATE_KEY"] == []


# ---------------------------------------------------------------------------
# 6. Pydantic 契约只派生 registry 规则，不维护第二份定义
# ---------------------------------------------------------------------------
def test_pydantic_models_derive_constraints_from_registry() -> None:
    site = SiteRecord(**SITE_OK)
    assert site.site_type == "DC"

    with pytest.raises(ValueError):
        SiteRecord(**{**SITE_OK, "site_type": "WAREHOUSE"})
    with pytest.raises(ValueError):
        SiteRecord(**{**SITE_OK, "latitude": 95.0})
    with pytest.raises(ValueError):
        SiteRecord(**{**SITE_OK, "open_hours_json": "{not json}"})
    with pytest.raises(ValueError):
        SiteRecord(**{**SITE_OK, "dock_gates_count": -1})
    with pytest.raises(ValueError):
        SiteRecord(**{**SITE_OK, "site_id": ""})

    with pytest.raises(ValueError):
        ProductRecord(**{**PRODUCT_OK, "unit_weight_kg": 0.0})
    with pytest.raises(ValueError):
        ProductRecord(**{**PRODUCT_OK, "base_unit": "ton"})
    with pytest.raises(ValueError):
        ProductRecord(**{**PRODUCT_OK, "unit_value": -1.0})

    assert reg.pydantic_field_kwargs("products", "unit_weight_kg") == {"gt": 0.0}
    assert reg.enum_values("products", "base_unit") == ("pcs", "kg", "m3", "pallet")


def test_overlay_model_defaults_and_enums_come_from_registry() -> None:
    overlay = ScenarioOverlay(scenario_id="SC_1")
    assert overlay.changeover_time_multiplier == 1.0
    assert overlay.facility_expenses_mode == "append"
    assert overlay.period_demand_multipliers == {}
    overlay.period_demand_multipliers["W01"] = 1.2
    assert ScenarioOverlay(scenario_id="SC_2").period_demand_multipliers == {}  # 默认值不共享

    assert InventoryScaleRule(site_type="DC").target_max_multiplier == 1.0
    assert EventSpec(
        event_id="E1",
        name="停机",
        event_type="FacilityStateChange",
        target_kind="Facility",
        target_object="PLT_SH",
    ).occurrence_type == "Date"
    assert FacilityExpenseSpec(facility_id="DC_BJ", expense_type="carryingCost", value_cny=1.0).time_unit == "day"

    with pytest.raises(ValueError):
        EventSpec(
            event_id="E1",
            name="停机",
            event_type="Explosion",
            target_kind="Facility",
            target_object="PLT_SH",
        )
    with pytest.raises(ValueError):
        InventoryScaleRule(safety_stock_multiplier=0.0)


def test_validate_value_executes_single_field_rule() -> None:
    assert [i.code for i in validate_value("sites", "open_hours_json", "{bad}")] == ["E_FORMAT"]
    assert validate_value("sites", "open_hours_json", '{"a": 1}') == []
    assert [i.code for i in validate_value("products", "base_unit", "ton")] == ["E_ENUM"]
    assert [i.code for i in validate_value("sites", "timezone", "CST")] == ["E_TIMEZONE"]
    assert validate_value("sites", "timezone", "Asia/Shanghai") == []
    assert validate_value("bom", "anything", 1) == []  # 未登记表不产生问题


# ---------------------------------------------------------------------------
# 7. 既有案例数据不得被新规则阻断
# ---------------------------------------------------------------------------
def _read_case_frames(case_dir: Path) -> dict[str, pd.DataFrame]:
    base = case_dir / "base"
    lanes_path = base / "transport_lanes_and_rates.csv"
    policies_path = base / "inventory_policies.csv"
    return {
        "sites": pd.read_csv(base / "sites.csv", dtype={"open_hours_json": str}),
        "products": pd.read_csv(base / "products.csv"),
        "transport_lanes": pd.read_csv(lanes_path) if lanes_path.is_file() else pd.DataFrame(),
        "inventory_policies": pd.read_csv(policies_path) if policies_path.is_file() else pd.DataFrame(),
        "demand_orders": pd.read_csv(base / "customer_demand_orders.csv"),
    }


def test_existing_case_bundles_pass_registry_rules() -> None:
    case_dirs = sorted(p.parent for p in CASES_DIR.rglob("case.yaml"))
    assert case_dirs, "未找到任何案例包"
    for case_dir in case_dirs:
        report = validate_bundle(_read_case_frames(case_dir))
        assert report.blocking is False, f"{case_dir.name}: {[i.to_message() for i in report.errors[:5]]}"


# ---------------------------------------------------------------------------
# 8. API：元数据 / 候选值 / 结构化报告 / 阻断语义
# ---------------------------------------------------------------------------
@pytest.fixture()
def studio_client(tmp_path: Path):
    case_copy = tmp_path / "sandbox_24w"
    shutil.copytree(CASES_DIR / "examples" / "sandbox_24w", case_copy)
    db_path = tmp_path / "project.sqlite"
    sync_case_to_db(case_copy, db_path)
    cfg = AppConfig(
        root_dir=tmp_path,
        project_db=db_path,
        cases_dir=tmp_path,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "ui_dist_missing",
        auto_bootstrap=False,
    )
    with TestClient(create_app(cfg)) as client:
        scenarios = client.get("/api/projects/sandbox_24w/scenarios").json()["scenarios"]
        scenario_id = scenarios[0]["scenario_id"]
        yield client, scenario_id, db_path


def test_preview_returns_registry_metadata_and_reference_options(studio_client) -> None:
    client, scenario_id, _ = studio_client
    resp = client.get(f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/transport_lanes?limit=5")
    assert resp.status_code == 200
    data = resp.json()

    assert data["table_meta"]["key_fields"] == ["lane_id"]
    assert data["table_meta"]["display_name"]
    cols = {c["name"]: c for c in data["column_schema"]}
    assert cols["transport_mode"]["enum"] == ["FTL", "LTL", "VAN", "RAIL", "PARCEL"]
    assert cols["origin_site_id"]["references"] == "sites.site_id"
    assert cols["lane_id"]["key"] is True
    assert set(data["reference_options"]) >= {"origin_site_id", "dest_site_id"}
    assert data["reference_options"]["origin_site_id"]

    # 未纳入首期的表：table_meta 为空，列元数据标记 in_registry=False
    bom = client.get(f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/bom?limit=1")
    assert bom.status_code == 200
    assert bom.json()["table_meta"] is None
    assert all(c.get("in_registry") is False for c in bom.json()["column_schema"])


def test_save_blocked_with_structured_report_and_db_untouched(studio_client) -> None:
    client, scenario_id, db_path = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/inventory_policies"
    orig = client.get(f"{url}?limit=5000").json()["rows"]

    bad_rows = copy.deepcopy(orig)
    bad_rows[0]["target_max_S"] = 1.0  # 与 safety_stock_s 倒挂
    bad_rows[0]["safety_stock_s"] = 999999.0

    dry = client.put(url, json={"rows": bad_rows, "dry_run": True, "write_back_csv": False})
    assert dry.status_code == 200
    dry_json = dry.json()
    assert dry_json["valid"] is False
    assert dry_json["report"]["blocking"] is True
    codes = {i["code"] for i in dry_json["report"]["issues"]}
    assert "E_CROSS_FIELD" in codes
    assert any(i["row_index"] == 0 and i["field"] == "target_max_S" for i in dry_json["report"]["issues"])

    blocked = client.put(url, json={"rows": bad_rows, "dry_run": False, "write_back_csv": False})
    assert blocked.status_code == 422
    detail = blocked.json()["detail"]
    assert detail["report"]["blocking"] is True
    assert any(i["code"] == "E_CROSS_FIELD" for i in detail["report"]["issues"])

    # 阻断后工程库不得被写入
    after = client.get(f"{url}?limit=5000").json()["rows"]
    assert after == orig
    bundle = load_bundle_from_db(db_path, "sandbox_24w", scenario_id)
    assert float(bundle.inventory_policies.iloc[0]["target_max_S"]) == float(orig[0]["target_max_S"])


def test_foreign_key_error_reports_submitted_row_index(studio_client) -> None:
    """外键问题由跨表体检产出，行号必须是用户提交的原始行号。"""
    client, scenario_id, _ = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/inventory_policies"
    rows = client.get(f"{url}?limit=5000").json()["rows"]

    bad_rows = copy.deepcopy(rows)
    bad_rows[2]["facility_id"] = "GHOST_SITE"  # 提交行 2：外键不存在

    dry = client.put(url, json={"rows": bad_rows, "dry_run": True, "write_back_csv": False})
    assert dry.status_code == 200
    body = dry.json()
    assert body["valid"] is False
    fk = [i for i in body["report"]["issues"] if i["code"] == "E_FK_NOT_FOUND"]
    assert len(fk) == 1
    assert fk[0]["row_index"] == 2
    assert fk[0]["field"] == "facility_id"


def test_cross_table_audit_is_skipped_when_row_errors_exist(studio_client) -> None:
    """已知限制：存在行级 ERROR 时不执行跨表/外键体检（避免不完整数据框产生误报）。"""
    client, scenario_id, _ = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/inventory_policies"
    rows = client.get(f"{url}?limit=5000").json()["rows"]

    bad_rows = copy.deepcopy(rows)
    bad_rows[0]["safety_stock_s"] = -1.0  # 行级 ERROR
    bad_rows[2]["facility_id"] = "GHOST_SITE"  # 跨表问题，本轮不产出

    dry = client.put(url, json={"rows": bad_rows, "dry_run": True, "write_back_csv": False})
    assert dry.status_code == 200
    codes = {i["code"] for i in dry.json()["report"]["issues"]}
    assert "E_RANGE" in codes
    assert "E_FK_NOT_FOUND" not in codes


def test_warning_does_not_block_save(studio_client, monkeypatch) -> None:
    """WARNING 不阻断保存；首期已无 WARNING 级业务规则，故临时降级 FTL 条件规则来验证该语义。"""
    client, scenario_id, _ = studio_client
    lanes_rule = reg.get_table("transport_lanes")
    downgraded = replace(
        lanes_rule,
        conditional_rules=tuple(replace(r, severity=reg.WARNING) for r in lanes_rule.conditional_rules),
    )
    monkeypatch.setitem(reg.TABLES, "transport_lanes", downgraded)

    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/transport_lanes"
    rows = client.get(f"{url}?limit=5000").json()["rows"]
    rows[0]["transport_mode"] = "FTL"
    rows[0]["capacity_weight_kg"] = 0.0  # 触发条件规则（本次临时降级为 WARNING）

    dry = client.put(url, json={"rows": rows, "dry_run": True, "write_back_csv": False})
    assert dry.status_code == 200
    body = dry.json()
    assert body["valid"] is True  # WARNING 不阻断
    assert body["warnings"]
    assert body["report"]["counts"]["WARNING"] >= 1
    assert body["report"]["blocking"] is False
    # 同一问题不得被行级校验与跨表体检重复计数（合并报告须去重）
    cond_row0 = [
        i
        for i in body["report"]["issues"]
        if i["code"] == "E_CONDITIONAL" and i["row_index"] == 0 and i["field"] == "capacity_weight_kg"
    ]
    assert len(cond_row0) == 1
    fingerprints = [
        (i["table"], i["row_id"], i["field"], i["code"], i["message"]) for i in body["report"]["issues"]
    ]
    assert len(fingerprints) == len(set(fingerprints))


# ---------------------------------------------------------------------------
# 9. 回写 CSV：未登记列（如 demand_wave）不得被静默删除
# ---------------------------------------------------------------------------
def _demand_orders_csv(client) -> Path:
    projects = client.get("/api/projects").json()["projects"]
    case_dir = next(p["case_dir"] for p in projects if p["project_id"] == "sandbox_24w")
    return Path(case_dir) / "base" / "customer_demand_orders.csv"


def test_csv_write_back_preserves_unregistered_columns(studio_client) -> None:
    """回写 base/customer_demand_orders.csv 时必须保留未登记列 demand_wave，新增行该列留空。"""
    client, scenario_id, _ = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/demand_orders"
    rows = client.get(f"{url}?limit=5000").json()["rows"]
    assert rows, "sandbox_24w 应包含客户需求订单"

    csv_file = _demand_orders_csv(client)
    before = pd.read_csv(csv_file, dtype=str, keep_default_na=False)
    assert "demand_wave" in before.columns, "案例 CSV 含未登记列 demand_wave"
    wave_before = dict(zip(before["trace_id"], before["demand_wave"]))
    edited_trace = rows[0]["trace_id"]
    new_qty = float(rows[0]["order_qty"]) + 1.0

    # 1) 改数量后回写：未登记列与列顺序原样保留，登记列按新值落盘
    rows[0]["order_qty"] = new_qty
    saved = client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    assert saved.status_code == 200, saved.text
    assert saved.json()["written_csv_path"]

    after = pd.read_csv(csv_file, dtype=str, keep_default_na=False)
    assert list(after.columns) == list(before.columns)
    assert dict(zip(after["trace_id"], after["demand_wave"])) == wave_before
    assert float(after.loc[after["trace_id"] == edited_trace, "order_qty"].iloc[0]) == pytest.approx(new_qty)

    # 2) 新增行回写：未登记列留空，其余行保持原值
    new_row = copy.deepcopy(rows[0])
    new_row["trace_id"] = "TRACE_WRITE_BACK_NEW"
    resp_new = client.put(url, json={"rows": rows + [new_row], "dry_run": False, "write_back_csv": True})
    assert resp_new.status_code == 200, resp_new.text

    after_new = pd.read_csv(csv_file, dtype=str, keep_default_na=False)
    assert "demand_wave" in after_new.columns
    new_lines = after_new[after_new["trace_id"] == "TRACE_WRITE_BACK_NEW"]
    assert len(new_lines) == 1
    assert new_lines.iloc[0]["demand_wave"] == ""
    wave_after = dict(zip(after_new["trace_id"], after_new["demand_wave"]))
    for trace_id, wave in wave_before.items():
        assert wave_after[trace_id] == wave


def test_csv_write_back_blocked_when_unregistered_columns_cannot_be_aligned(studio_client) -> None:
    """现有 CSV 主键重复导致未登记列无法对齐时，必须显式阻止回写（400）且不改动磁盘文件。"""
    client, scenario_id, _ = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/demand_orders"
    rows = client.get(f"{url}?limit=5000").json()["rows"]
    csv_file = _demand_orders_csv(client)

    broken = pd.read_csv(csv_file, dtype=str, keep_default_na=False)
    broken.loc[1, "trace_id"] = broken.loc[0, "trace_id"]  # 制造重复主键
    broken.to_csv(csv_file, index=False, encoding="utf-8")
    broken_text = csv_file.read_text(encoding="utf-8")

    resp = client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "未登记列" in detail and "重复主键" in detail
    assert csv_file.read_text(encoding="utf-8") == broken_text  # 文件未被改写

    # 工程库同样不得被写入（异常发生在提交之前）
    after_rows = client.get(f"{url}?limit=5000").json()["rows"]
    assert after_rows == rows


# ---------------------------------------------------------------------------
# 9.1 评审 P1-01：未登记列只允许按主键对齐，禁止退化为按行位置匹配
# ---------------------------------------------------------------------------
def test_csv_write_back_aligns_by_key_when_existing_rows_are_reordered(studio_client) -> None:
    """等行数 + 乱序：未登记列必须按主键对齐，需求波次不得串行。"""
    client, scenario_id, _ = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/demand_orders"
    rows = client.get(f"{url}?limit=5000").json()["rows"]
    assert len(rows) >= 2

    csv_file = _demand_orders_csv(client)
    before = pd.read_csv(csv_file, dtype=str, keep_default_na=False)
    wave_before = dict(zip(before["trace_id"], before["demand_wave"]))
    assert len(set(wave_before.values())) >= 2, "案例需至少包含两种需求波次才能验证错配"

    # 磁盘 CSV 行序整体反转（行数不变），仅提交侧第一行改数量
    shuffled = before.iloc[::-1].reset_index(drop=True)
    shuffled.to_csv(csv_file, index=False, encoding="utf-8")
    rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0

    resp = client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    assert resp.status_code == 200, resp.text

    after = pd.read_csv(csv_file, dtype=str, keep_default_na=False)
    assert len(after) == len(before)  # 等行数
    assert dict(zip(after["trace_id"], after["demand_wave"])) == wave_before  # 按主键对齐，未串行


def test_csv_write_back_blocked_when_primary_key_column_missing(studio_client) -> None:
    """评审实测场景：等行数 + 乱序 + 现有 CSV 缺主键列 → 必须 400，且 CSV 与工程库均不变。"""
    client, scenario_id, _ = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/demand_orders"
    rows = client.get(f"{url}?limit=5000").json()["rows"]
    csv_file = _demand_orders_csv(client)

    broken = pd.read_csv(csv_file, dtype=str, keep_default_na=False)
    broken = broken.drop(columns=["trace_id"]).iloc[::-1].reset_index(drop=True)  # 缺主键 + 乱序
    broken.to_csv(csv_file, index=False, encoding="utf-8")
    broken_text = csv_file.read_text(encoding="utf-8")

    resp = client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "未登记列" in detail and "主键" in detail and "禁止按行位置匹配" in detail
    assert csv_file.read_text(encoding="utf-8") == broken_text  # 磁盘文件未被改写

    after_rows = client.get(f"{url}?limit=5000").json()["rows"]
    assert after_rows == rows  # 工程库未被写入


def test_csv_write_back_blocked_when_existing_primary_key_blank(studio_client) -> None:
    """现有 CSV 存在空主键时无法安全对齐未登记列 → 必须 400，且 CSV 与工程库均不变。"""
    client, scenario_id, _ = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/demand_orders"
    rows = client.get(f"{url}?limit=5000").json()["rows"]
    csv_file = _demand_orders_csv(client)

    broken = pd.read_csv(csv_file, dtype=str, keep_default_na=False)
    broken.loc[0, "trace_id"] = ""  # 空主键
    broken.to_csv(csv_file, index=False, encoding="utf-8")
    broken_text = csv_file.read_text(encoding="utf-8")

    resp = client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    assert resp.status_code == 400
    assert "空主键" in resp.json()["detail"]
    assert csv_file.read_text(encoding="utf-8") == broken_text
    assert client.get(f"{url}?limit=5000").json()["rows"] == rows


def test_merge_unregistered_columns_guards(tmp_path: Path) -> None:
    """合并函数自身的守卫：提交侧空/重复主键、以及未纳入规范字段模型的表一律阻断。"""
    from engine.storage.repository import _merge_unregistered_csv_columns

    csv_file = tmp_path / "customer_demand_orders.csv"
    pd.DataFrame(
        {
            "trace_id": ["T1", "T2"],
            "order_qty": ["10", "20"],
            "demand_wave": ["W12_EAST_SURGE", "NORMAL"],
        }
    ).to_csv(csv_file, index=False, encoding="utf-8")

    coerced = pd.DataFrame({"trace_id": ["T1", "T2"], "order_qty": [11.0, 20.0]})
    merged = _merge_unregistered_csv_columns(csv_file, coerced, "demand_orders")
    assert list(merged.columns) == ["trace_id", "order_qty", "demand_wave"]
    assert list(merged["demand_wave"]) == ["W12_EAST_SURGE", "NORMAL"]

    # 提交侧空主键 / 重复主键：无法安全对齐，阻断
    with pytest.raises(ValueError, match="空主键"):
        _merge_unregistered_csv_columns(
            csv_file, pd.DataFrame({"trace_id": ["", "T2"], "order_qty": [1.0, 2.0]}), "demand_orders"
        )
    with pytest.raises(ValueError, match="重复主键"):
        _merge_unregistered_csv_columns(
            csv_file, pd.DataFrame({"trace_id": ["T1", "T1"], "order_qty": [1.0, 2.0]}), "demand_orders"
        )

    # 未纳入规范字段模型的表没有可用主键：存在未登记列时一律阻断（不再按行位置匹配）
    legacy_csv = tmp_path / "bom.csv"
    pd.DataFrame({"bom_id": ["B1"], "sku_id": ["SKU_1"], "legacy_note": ["x"]}).to_csv(
        legacy_csv, index=False, encoding="utf-8"
    )
    with pytest.raises(ValueError, match="未纳入规范字段模型"):
        _merge_unregistered_csv_columns(
            legacy_csv, pd.DataFrame({"bom_id": ["B1"], "sku_id": ["SKU_1"]}), "bom"
        )

    # 没有未登记列时行为不变（直接返回提交数据）
    plain_csv = tmp_path / "plain.csv"
    pd.DataFrame({"trace_id": ["T1"], "order_qty": ["10"]}).to_csv(plain_csv, index=False, encoding="utf-8")
    out = _merge_unregistered_csv_columns(plain_csv, pd.DataFrame({"trace_id": ["T1"], "order_qty": [12.0]}), "demand_orders")
    assert list(out.columns) == ["trace_id", "order_qty"]


# ---------------------------------------------------------------------------
# 10. 评审 P1-02：统一校验与情景加载器口径必须一致
# ---------------------------------------------------------------------------
def test_scenario_overlay_validation_rejects_loader_incompatible_empty_values() -> None:
    """评审实测三例：统一校验必须与加载器同样阻断，不得出现“校验通过、加载失败”。"""
    for payload, field in (
        ({"scenario_id": "SC_1", "period_demand_multipliers": {"W1": None}}, "period_demand_multipliers"),
        ({"scenario_id": "SC_1", "events": None}, "events"),
        ({"scenario_id": "SC_1", "changeover_time_multiplier": ""}, "changeover_time_multiplier"),
    ):
        report = validate_scenario_overlay(payload)
        assert report.blocking is True, payload
        assert any(i.field == field for i in report.errors), (payload, [(i.field, i.code) for i in report.errors])
        with pytest.raises(ValueError):
            ScenarioOverlay.model_validate(payload)


def test_scenario_overlay_validation_matches_loader_contract() -> None:
    """一致性矩阵：统一校验是否阻断 ⇔ ScenarioOverlay 是否可加载（双向）。"""
    event_ok = {
        "event_id": "E1",
        "name": "产线停机",
        "event_type": "FacilityStateChange",
        "target_kind": "Facility",
        "target_object": "PLT_SH",
    }
    base = {"scenario_id": "SC_1"}
    cases: list[dict] = [
        {},  # 缺必填
        base,
        {**base, "description": "说明"},
        {**base, "description": None},  # 显式空值
        {**base, "period_demand_multipliers": {}},
        {**base, "period_demand_multipliers": {"W1": 1.2}},
        {**base, "period_demand_multipliers": {"W1": None}},  # 评审实测
        {**base, "period_demand_multipliers": {"W1": ""}},
        {**base, "period_demand_multipliers": {"W1": "abc"}},
        {**base, "period_demand_multipliers": None},
        {**base, "period_demand_multipliers": [1.0]},
        {**base, "events": None},  # 评审实测
        {**base, "events": []},
        {**base, "events": [event_ok]},
        {**base, "events": ["not-an-object"]},
        {**base, "events": [{**event_ok, "occurrence_at": ""}]},
        {**base, "events": [{**event_ok, "probability": 1.5}]},
        {**base, "events": [{"event_id": "E2", "name": "缺类型", "target_kind": "Facility", "target_object": "PLT_SH"}]},
        {**base, "changeover_time_multiplier": ""},  # 评审实测
        {**base, "changeover_time_multiplier": None},
        {**base, "changeover_time_multiplier": 0.0},
        {**base, "changeover_time_multiplier": -1.0},
        {**base, "changeover_time_multiplier": "abc"},
        {**base, "facility_expenses_mode": "merge"},
        {**base, "facility_expenses_mode": None},
        {**base, "inventory_multipliers": [{"site_type": "DC", "safety_stock_multiplier": ""}]},
        {**base, "inventory_multipliers": [None]},
        {**base, "facility_expenses": [{"facility_id": "DC_BJ", "expense_type": "carryingCost", "value_cny": 1.0}]},
        {**base, "path_co2_per_unit": {"A->B": 0.5}},
        {**base, "path_co2_per_unit": {"A->B": None}},
        {**base, "unknown_key": 1},  # 未登记字段：仅提示，不阻断
    ]

    mismatches: list[tuple[dict, bool, bool]] = []
    for payload in cases:
        report = validate_scenario_overlay(payload)
        try:
            ScenarioOverlay.model_validate(payload)
            loader_ok = True
        except Exception:  # noqa: BLE001 - 契约拒绝即视为加载失败
            loader_ok = False
        if report.blocking is loader_ok:  # 期望：blocking == not loader_ok
            mismatches.append((payload, report.blocking, loader_ok))
    assert not mismatches, mismatches

    # 阻断时不得出现重复计数：同一 (table,row_id,field) 至多一条 ERROR
    report = validate_scenario_overlay({"scenario_id": "SC_1", "events": [{"event_id": "E2", "name": "缺类型"}]})
    keys = [(i.table, i.row_id, i.field) for i in report.errors]
    assert len(keys) == len(set(keys))


# ---------------------------------------------------------------------------
# 11. 评审 P1（跨存储一致性）：数据库提交是唯一真相点，CSV 提交后原子写盘
# ---------------------------------------------------------------------------
def _tmp_leftovers(csv_file: Path) -> list[str]:
    return sorted(p.name for p in csv_file.parent.iterdir() if p.name.endswith(".tmp"))


def test_csv_write_back_success_clears_marker_and_leaves_no_temp_file(studio_client) -> None:
    """成功路径：CSV 原子落盘、待同步标记清除、无临时文件残留。"""
    client, scenario_id, db_path = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/demand_orders"
    rows = client.get(f"{url}?limit=5000").json()["rows"]
    csv_file = _demand_orders_csv(client)

    rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0
    saved = client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["saved"] is True
    assert body["written_csv_path"]
    assert body["locally_edited"] is False
    assert body["csv_sync_pending"] is False
    assert body["csv_sync_error"] is None
    assert "demand_orders" not in get_locally_edited_tables(db_path, "sandbox_24w", scenario_id)
    assert _tmp_leftovers(csv_file) == []


def test_commit_failure_leaves_csv_and_db_untouched(studio_client, monkeypatch) -> None:
    """提交失败注入：CSV 与工程库均不得变化，且不得残留临时文件（评审 P1）。"""
    client, scenario_id, _ = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/demand_orders"
    rows_before = client.get(f"{url}?limit=5000").json()["rows"]
    rows = copy.deepcopy(rows_before)
    csv_file = _demand_orders_csv(client)
    csv_before = csv_file.read_bytes()
    rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0

    def _boom(self) -> None:  # noqa: ANN001 - 注入提交失败
        raise RuntimeError("injected commit failure")

    monkeypatch.setattr(Session, "commit", _boom)
    with pytest.raises(RuntimeError, match="injected commit failure"):
        client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    monkeypatch.undo()

    assert csv_file.read_bytes() == csv_before  # 旧实现会在提交前覆盖 CSV
    assert client.get(f"{url}?limit=5000").json()["rows"] == rows_before  # 工程库未变
    assert _tmp_leftovers(csv_file) == []


def test_csv_write_failure_keeps_db_saved_and_marker_pending(studio_client, monkeypatch) -> None:
    """写盘失败注入：工程库已保存、CSV 未变、标记保留、无临时文件；再次保存即可恢复。"""
    client, scenario_id, db_path = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/demand_orders"
    rows_before = client.get(f"{url}?limit=5000").json()["rows"]
    rows = copy.deepcopy(rows_before)
    csv_file = _demand_orders_csv(client)
    csv_before = csv_file.read_bytes()
    new_qty = float(rows[0]["order_qty"]) + 1.0
    rows[0]["order_qty"] = new_qty

    def _boom(src, dst) -> None:  # noqa: ANN001 - 注入原子替换失败
        raise OSError("injected replace failure")

    monkeypatch.setattr(os, "replace", _boom)
    resp = client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    monkeypatch.undo()

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["saved"] is True
    assert body["written_csv_path"] is None
    assert body["locally_edited"] is True
    assert body["csv_sync_pending"] is True
    assert body["csv_sync_error"] and "CSV 待同步" in body["csv_sync_error"]
    assert any("CSV 待同步" in w for w in body["warnings"])

    after_rows = client.get(f"{url}?limit=5000").json()["rows"]
    assert float(after_rows[0]["order_qty"]) == pytest.approx(new_qty)  # 库已提交
    assert csv_file.read_bytes() == csv_before  # CSV 保持旧内容
    assert "demand_orders" in get_locally_edited_tables(db_path, "sandbox_24w", scenario_id)  # 标记保留
    assert _tmp_leftovers(csv_file) == []

    # 重放恢复：再次保存并回写即回到一致状态
    replay = client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    assert replay.status_code == 200, replay.text
    assert replay.json()["csv_sync_pending"] is False
    assert replay.json()["locally_edited"] is False
    assert "demand_orders" not in get_locally_edited_tables(db_path, "sandbox_24w", scenario_id)
    after_csv = pd.read_csv(csv_file, dtype=str, keep_default_na=False)
    edited = after_csv[after_csv["trace_id"] == rows[0]["trace_id"]]
    assert float(edited["order_qty"].iloc[0]) == pytest.approx(new_qty)


def test_mid_write_crash_does_not_truncate_existing_csv(studio_client, monkeypatch) -> None:
    """写入中途崩溃注入：原 CSV 不得被截断（临时文件 + 原子替换）。"""
    client, scenario_id, _ = studio_client
    url = f"/api/projects/sandbox_24w/scenarios/{scenario_id}/tables/demand_orders"
    rows = client.get(f"{url}?limit=5000").json()["rows"]
    csv_file = _demand_orders_csv(client)
    csv_before = csv_file.read_bytes()

    def _partial(self, path_or_buf=None, *args, **kwargs) -> None:  # noqa: ANN001 - 注入半截写入后崩溃
        Path(path_or_buf).write_text("trace_id,order_qty\nTRC-01-0001", encoding="utf-8")
        raise RuntimeError("injected mid-write crash")

    monkeypatch.setattr(pd.DataFrame, "to_csv", _partial)
    resp = client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    monkeypatch.undo()

    assert resp.status_code == 200, resp.text
    assert resp.json()["csv_sync_pending"] is True
    assert csv_file.read_bytes() == csv_before  # 原文件完整未变
    assert _tmp_leftovers(csv_file) == []

