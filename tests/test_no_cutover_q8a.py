"""2.5a 验收：NO-L2/L3 11 张规范表 Q8-A 持久化 + P3.3 门禁覆盖 + 旧库三向验证。

覆盖范围：
- Q8-A：只新增 11 张表，既有表 DDL 与数据零变化；旧库升级 / 回滚 / 重建三向验证；
- 情景级读写：合法行可写入并按规范字段模型列顺序读回；非法行与重复主键整批拒绝、不写库；
- 门禁覆盖：11 张表全部进入输入快照哈希（写入即改变哈希、行序无关），且库内非法行会被
  ``_validate_inputs`` 判为 ``ERROR`` 并阻断运行（``HASH_VERSION`` = ``p33-input-v2``）。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine import schema_registry as registry
from engine.run_gate import HASH_VERSION, compute_input_data_hash, evaluate_run_gate
from engine.storage import models as orm
from engine.storage.repository import (
    NO_SCENARIO_TABLE_NAMES,
    NO_SCENARIO_TABLES,
    init_project_db,
    load_bundle_from_db,
    load_no_scenario_table,
    load_no_scenario_tables,
    sync_case_to_db,
    update_no_scenario_table_in_db,
    update_scenario_table_in_db,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT_DIR / "cases"
CASE_ID = "sandbox_24w"
SCENARIO_ID = "Anylo_Sandbox_24W_SIM"

#: 11 张表的 ORM 行类（与 repository.NO_SCENARIO_TABLES 一一对应）
_ROW_CLASSES: dict[str, type[Any]] = {
    "site_facility_options": orm.SiteFacilityOptionRow,
    "assets_constraints": orm.AssetsConstraintRow,
    "facility_capacity_tiers": orm.FacilityCapacityTierRow,
    "no_business_rules": orm.NoBusinessRuleRow,
    "no_tariffs": orm.NoTariffRow,
    "no_piecewise_rates": orm.NoPiecewiseRateRow,
    "no_revenue_rates": orm.NoRevenueRateRow,
    "no_safety_stock_targets": orm.NoSafetyStockTargetRow,
    "no_outage_windows": orm.NoOutageWindowRow,
    "no_planning_buckets": orm.NoPlanningBucketRow,
    "no_carbon_factors": orm.NoCarbonFactorRow,
}


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    """沙箱案例副本 + 独立工程库（含 11 张新表）。"""
    case_copy = tmp_path / CASE_ID
    shutil.copytree(CASES_DIR / "examples" / CASE_ID, case_copy)
    db = tmp_path / "project.sqlite"
    sync_case_to_db(case_copy, db)
    return db


def _table_ddl_and_counts(db: Path) -> tuple[dict[str, Any], dict[str, int]]:
    with closing(sqlite3.connect(db)) as conn:
        ddl = {name: sql for name, sql in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")}
        counts = {name: int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]) for name in ddl}
    return ddl, counts


def _bundle_ids(db: Path) -> dict[str, str]:
    bundle = load_bundle_from_db(db, CASE_ID, SCENARIO_ID)
    return {
        "site_id": str(bundle.sites["site_id"].iloc[0]),
        "sku_id": str(bundle.products["sku_id"].iloc[0]),
        "lane_id": str(bundle.transport_lanes["lane_id"].iloc[0]),
    }


def _valid_row(table_name: str, ids: dict[str, str]) -> dict[str, Any]:
    """每张表一条满足规范字段模型的合法行（用于证明哈希覆盖与读写往返）。"""
    rows: dict[str, dict[str, Any]] = {
        "site_facility_options": {
            "site_id": ids["site_id"],
            "inclusion_type": "CONSIDER",
            "initially_open": False,
            "initial_cost": 1.0,
            "closing_cost": 2.0,
            "other_cost_per_day": 3.0,
        },
        "assets_constraints": {
            "constraint_id": "AC_1",
            "group_name": "GROUP_1",
            "site_ids": json.dumps([ids["site_id"]]),
            "min_open": 1,
        },
        "facility_capacity_tiers": {
            "site_id": ids["site_id"],
            "tier_name": "TIER_1",
            "capacity_pallets": 1000.0,
            "capex": 100.0,
            "maintenance_per_period": 1.0,
        },
        "no_business_rules": {
            "rule_id": "BR_1",
            "rule_type": "MOQ",
            "enabled": True,
            "sku_ids": json.dumps([ids["sku_id"]]),
            "min_qty": 10.0,
        },
        "no_tariffs": {
            "tariff_id": "TF_1",
            "from_scope": "CN",
            "to_scope": "US",
            "tariff_type": "COMPOUND",
            "ad_valorem": 0.05,
            "fixed_per_unit": 1.0,
            "tax_base": "AUTO",
        },
        "no_piecewise_rates": {
            "rate_id": "PR_1",
            "rate_kind": "TIERED_RATE",
            "scope_type": "LANE",
            "scope_id": ids["lane_id"],
            "tier_from": 0.0,
            "tier_to": 100.0,
            "unit_rate": 2.0,
            "fixed_fee": 0.0,
        },
        "no_revenue_rates": {
            "rate_id": "RV_1",
            "sku_id": ids["sku_id"],
            "selling_price": 9.9,
        },
        "no_safety_stock_targets": {
            "target_id": "SS_1",
            "site_id": ids["site_id"],
            "sku_id": ids["sku_id"],
            "min_qty": 5.0,
            "penalty_per_unit": 0.0,
        },
        "no_outage_windows": {
            "event_id": "OW_1",
            "target_type": "SITE",
            "target_id": ids["site_id"],
            "period_from": "2027-01",
            "period_to": "2027-02",
            "capacity_factor": 0.5,
        },
        "no_planning_buckets": {
            "bucket_id": "PB_1",
            "bucket_type": "WEEK",
            "start_date": "2027-01-04T00:00:00",
            "end_date": "2027-01-10T23:59:59",
            "sequence": 1,
        },
        "no_carbon_factors": {
            "factor_id": "CF_1",
            "lane_id": ids["lane_id"],
            "kg_co2e_per_unit": 0.1,
            "kg_co2e_per_unit_km": 0.001,
            "distance_km": 100.0,
        },
    }
    return rows[table_name]


#: 每张表一条**非法**行 + 期望的错误码（用于证明门禁校验覆盖 11 张表）。
#: 注入走 ORM 直写（模拟历史脏数据 / 外部导入），因此必须满足库层 NOT NULL：
#: 声明了默认值的列由 ORM 默认值补齐，未声明默认值的必填列在行内显式给出。
_BAD_ROWS: dict[str, tuple[dict[str, Any], str]] = {
    "site_facility_options": ({"site_id": "__NO_SUCH_SITE__"}, "E_FK_NOT_FOUND"),
    "assets_constraints": (
        {"constraint_id": "AC_BAD", "group_name": "G", "site_ids": '["S"]', "min_open": -1},
        "E_RANGE",
    ),
    "facility_capacity_tiers": (
        {"site_id": "__NO_SUCH_SITE__", "tier_name": "T", "capacity_pallets": 1.0},
        "E_FK_NOT_FOUND",
    ),
    "no_business_rules": ({"rule_id": "BR_BAD", "rule_type": "NOT_A_RULE"}, "E_ENUM"),
    "no_tariffs": (
        {"tariff_id": "TF_BAD", "from_scope": "CN", "to_scope": "US", "tariff_type": "FLAT"},
        "E_ENUM",
    ),
    "no_piecewise_rates": (
        {"rate_id": "PR_BAD", "rate_kind": "BAD_KIND", "scope_type": "LANE", "scope_id": "L", "tier_from": 0.0},
        "E_ENUM",
    ),
    "no_revenue_rates": ({"rate_id": "RV_BAD", "sku_id": "__NO_SUCH_SKU__", "selling_price": 1.0}, "E_FK_NOT_FOUND"),
    "no_safety_stock_targets": (
        {"target_id": "SS_BAD", "site_id": "__NO_SUCH_SITE__", "sku_id": "__NO_SUCH_SKU__", "min_qty": 1.0},
        "E_FK_NOT_FOUND",
    ),
    "no_outage_windows": (
        {
            "event_id": "OW_BAD",
            "target_type": "BAD_TARGET",
            "target_id": "X",
            "period_from": "2027-01",
            "period_to": "2027-02",
        },
        "E_ENUM",
    ),
    "no_planning_buckets": (
        {
            "bucket_id": "PB_BAD",
            "bucket_type": "QUARTER",
            "start_date": "2027-01-01T00:00:00",
            "end_date": "2027-01-07T00:00:00",
            "sequence": 1,
        },
        "E_ENUM",
    ),
    "no_carbon_factors": ({"factor_id": "CF_BAD", "lane_id": "__NO_SUCH_LANE__"}, "E_FK_NOT_FOUND"),
}


def _inject_rows(db: Path, table_name: str, rows: list[dict[str, Any]]) -> None:
    """绕过保存门禁直接写库（模拟历史脏数据 / 外部导入），用于验证门禁能查出问题。"""
    row_cls = _ROW_CLASSES[table_name]
    engine = init_project_db(db)
    try:
        with Session(engine) as session:
            scen = session.scalar(
                select(orm.ScenarioRow).where(
                    orm.ScenarioRow.project_id == CASE_ID,
                    orm.ScenarioRow.scenario_id == SCENARIO_ID,
                )
            )
            assert scen is not None
            session.add_all([row_cls(scenario_pk=scen.id, **row) for row in rows])
            session.commit()
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Q8-A 存储：三向验证（升级 / 回滚 / 重建）
# ---------------------------------------------------------------------------
def test_q8a_no_tables_three_way_verification(tmp_path: Path) -> None:
    """只增 11 张新表：旧库升级后既有表 DDL/数据不变；回滚（删新表）不破坏既有读写；重建库同样具备新表。"""
    case_copy = tmp_path / CASE_ID
    shutil.copytree(CASES_DIR / "examples" / CASE_ID, case_copy)
    db = tmp_path / "old_project.sqlite"
    sync_case_to_db(case_copy, db)

    # 旧库基线：移除 11 张新表（模拟升级前）
    with closing(sqlite3.connect(db)) as conn:
        for name in NO_SCENARIO_TABLE_NAMES:
            conn.execute(f'DROP TABLE IF EXISTS "{name}"')
        conn.commit()
    before_ddl, before_counts = _table_ddl_and_counts(db)
    assert not [name for name in NO_SCENARIO_TABLE_NAMES if name in before_ddl]

    # ① 升级：只补新表
    engine = init_project_db(db)
    engine.dispose()
    after_ddl, after_counts = _table_ddl_and_counts(db)
    for name in NO_SCENARIO_TABLE_NAMES:
        assert name in after_ddl, f"升级后缺少新表 {name}"
    for name, sql in before_ddl.items():
        assert after_ddl[name] == sql, f"既有表 {name} 的 DDL 被改动"
        assert after_counts[name] == before_counts[name], f"既有表 {name} 的数据被改动"

    # 新表列清单 = id + scenario_pk + 规范字段模型声明的字段（顺序一致）
    with closing(sqlite3.connect(db)) as conn:
        for name in NO_SCENARIO_TABLE_NAMES:
            cols = [row[1] for row in conn.execute(f'PRAGMA table_info("{name}")')]
            expected = ["id", "scenario_pk"] + [f.name for f in registry.get_table(name).fields]
            assert cols == expected, f"{name} 列清单与规范字段模型不一致: {cols}"

    # 升级后可读写（两张代表性表：NO-L2 + NO-L3）
    ids = _bundle_ids(db)
    res_l2 = update_no_scenario_table_in_db(
        db, CASE_ID, SCENARIO_ID, "site_facility_options", [_valid_row("site_facility_options", ids)]
    )
    assert res_l2["saved"] is True, res_l2["errors"]
    res_l3 = update_no_scenario_table_in_db(
        db, CASE_ID, SCENARIO_ID, "no_planning_buckets", [_valid_row("no_planning_buckets", ids)]
    )
    assert res_l3["saved"] is True, res_l3["errors"]
    loaded = load_no_scenario_table(db, CASE_ID, SCENARIO_ID, "no_planning_buckets")
    assert list(loaded.columns) == [f.name for f in registry.get_table("no_planning_buckets").fields]
    assert loaded.iloc[0]["bucket_id"] == "PB_1"
    assert str(loaded.iloc[0]["start_date"]) == "2027-01-04T00:00:00"
    assert int(loaded.iloc[0]["sequence"]) == 1
    assert set(load_no_scenario_tables(db, CASE_ID, SCENARIO_ID)) == set(NO_SCENARIO_TABLE_NAMES)

    # ② 回滚：删除新表后既有读写链路不受影响；再次升级幂等
    with closing(sqlite3.connect(db)) as conn:
        for name in NO_SCENARIO_TABLE_NAMES:
            conn.execute(f'DROP TABLE "{name}"')
        conn.commit()
    bundle = load_bundle_from_db(db, CASE_ID, SCENARIO_ID)
    assert not bundle.sites.empty
    res = update_scenario_table_in_db(
        db, CASE_ID, SCENARIO_ID, "sites", bundle.sites.to_dict("records"), write_back_csv=False
    )
    assert res["saved"] is True, res["errors"]
    assert evaluate_run_gate(db, CASE_ID, SCENARIO_ID).reason_code == "NOT_CONFIRMED"
    engine = init_project_db(db)
    engine.dispose()
    after_rollback_ddl, after_rollback_counts = _table_ddl_and_counts(db)
    for name in NO_SCENARIO_TABLE_NAMES:
        assert name in after_rollback_ddl
        assert after_rollback_counts[name] == 0, f"再次升级后 {name} 应为空表"
    for name, sql in before_ddl.items():
        assert after_rollback_ddl[name] == sql, f"回滚后既有表 {name} 的 DDL 被改动"

    # ③ 重建：全新库同样具备 11 张新表
    rebuilt = tmp_path / "rebuilt.sqlite"
    sync_case_to_db(case_copy, rebuilt)
    rebuilt_ddl, rebuilt_counts = _table_ddl_and_counts(rebuilt)
    for name in NO_SCENARIO_TABLE_NAMES:
        assert name in rebuilt_ddl
        assert rebuilt_counts[name] == 0


# ---------------------------------------------------------------------------
# 门禁覆盖：哈希 + 校验
# ---------------------------------------------------------------------------
def test_hash_version_is_v2_and_covers_all_11_tables(db_path: Path) -> None:
    """``HASH_VERSION`` 递增为 ``p33-input-v2``；11 张表逐张写入都会改变输入快照哈希。"""
    assert HASH_VERSION == "p33-input-v2"
    ids = _bundle_ids(db_path)
    h0 = compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)
    assert h0 == compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)

    for name in NO_SCENARIO_TABLE_NAMES:
        res = update_no_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, name, [_valid_row(name, ids)])
        assert res["saved"] is True, f"{name}: {res['errors']}"
        assert compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID) != h0, f"{name} 未进入输入快照哈希"

    # 全部 11 张表都有数据时哈希稳定
    h_all = compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)
    assert h_all == compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)

    # 行序无关：把某张表的两行顺序反转后哈希不变
    second = dict(_valid_row("no_business_rules", ids))
    second["rule_id"] = "BR_2"
    rows = [_valid_row("no_business_rules", ids), second]
    res = update_no_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "no_business_rules", rows)
    assert res["saved"] is True, res["errors"]
    h_forward = compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)
    res = update_no_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "no_business_rules", list(reversed(rows)))
    assert res["saved"] is True, res["errors"]
    assert compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID) == h_forward


@pytest.mark.parametrize("table_name", NO_SCENARIO_TABLE_NAMES)
def test_gate_blocks_on_invalid_row_in_each_no_table(db_path: Path, table_name: str) -> None:
    """库内任一 NO 表出现非法行 → 门禁判 ``VALIDATION_ERROR``，并给出该表的单元格级问题。"""
    assert evaluate_run_gate(db_path, CASE_ID, SCENARIO_ID).error_count == 0

    bad_row, expected_code = _BAD_ROWS[table_name]
    _inject_rows(db_path, table_name, [bad_row])

    decision = evaluate_run_gate(db_path, CASE_ID, SCENARIO_ID)
    assert decision.passed is False
    assert decision.reason_code == "VALIDATION_ERROR"
    assert decision.status_code == 422
    assert decision.error_count >= 1
    issues = [
        item
        for item in decision.report["issues"]
        if item["table"] == table_name and item["severity"] == registry.ERROR
    ]
    assert issues, f"{table_name} 的非法行未被门禁查出: {decision.report['issues']}"
    assert any(item["code"] == expected_code for item in issues), issues


# ---------------------------------------------------------------------------
# 情景级读写函数：强校验、原子替换与 fail-closed
# ---------------------------------------------------------------------------
def test_update_no_scenario_table_rejects_bad_rows_without_writing(db_path: Path) -> None:
    ids = _bundle_ids(db_path)
    h0 = compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)

    # 未登记的表名直接拒绝
    with pytest.raises(KeyError):
        load_no_scenario_table(db_path, CASE_ID, SCENARIO_ID, "no_such_table")
    with pytest.raises(KeyError):
        update_no_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "no_such_table", [])

    # 非法行（外键不存在）→ 不写库
    bad_fk = _valid_row("site_facility_options", ids)
    bad_fk["site_id"] = "__NO_SUCH_SITE__"
    res = update_no_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "site_facility_options", [bad_fk])
    assert res["valid"] is False and res["saved"] is False
    assert any(item["code"] == "E_FK_NOT_FOUND" for item in res["report"]["issues"])
    assert load_no_scenario_table(db_path, CASE_ID, SCENARIO_ID, "site_facility_options").empty

    # 必填字段缺失 → 不写库
    res = update_no_scenario_table_in_db(
        db_path, CASE_ID, SCENARIO_ID, "site_facility_options", [{"site_id": ids["site_id"]}]
    )
    assert res["valid"] is False and res["saved"] is False
    assert any(item["code"] == "E_REQUIRED" for item in res["report"]["issues"])

    # 重复业务主键 → 整批拒绝
    row = _valid_row("no_tariffs", ids)
    res = update_no_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "no_tariffs", [row, dict(row)])
    assert res["valid"] is False and res["saved"] is False
    assert any(item["code"] == "E_DUPLICATE_KEY" for item in res["report"]["issues"])
    assert load_no_scenario_table(db_path, CASE_ID, SCENARIO_ID, "no_tariffs").empty

    # json 字段必须提交 JSON 文本
    bad_json = _valid_row("assets_constraints", ids)
    bad_json["site_ids"] = [ids["site_id"]]
    res = update_no_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "assets_constraints", [bad_json])
    assert res["valid"] is False and res["saved"] is False

    # dry_run 只校验不写库
    res = update_no_scenario_table_in_db(
        db_path, CASE_ID, SCENARIO_ID, "no_carbon_factors", [_valid_row("no_carbon_factors", ids)], dry_run=True
    )
    assert res["valid"] is True and res["saved"] is False and res["dry_run"] is True
    assert load_no_scenario_table(db_path, CASE_ID, SCENARIO_ID, "no_carbon_factors").empty

    # 全部失败路径都没有改动库内容
    assert compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID) == h0


def test_update_no_scenario_table_replaces_rows_atomically(db_path: Path) -> None:
    """写入为原子替换：第二次提交只保留新行，旧行不残留。"""
    ids = _bundle_ids(db_path)
    first = _valid_row("no_revenue_rates", ids)
    res = update_no_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "no_revenue_rates", [first])
    assert res["saved"] is True and res["row_count"] == 1

    second = dict(first)
    second["rate_id"] = "RV_2"
    second["selling_price"] = 12.5
    res = update_no_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "no_revenue_rates", [second])
    assert res["saved"] is True and res["row_count"] == 1

    loaded = load_no_scenario_table(db_path, CASE_ID, SCENARIO_ID, "no_revenue_rates")
    assert loaded["rate_id"].tolist() == ["RV_2"]
    assert float(loaded.iloc[0]["selling_price"]) == 12.5

    # 空提交 = 清空该情景该表
    res = update_no_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "no_revenue_rates", [])
    assert res["saved"] is True and res["row_count"] == 0
    assert load_no_scenario_table(db_path, CASE_ID, SCENARIO_ID, "no_revenue_rates").empty


def test_no_tables_registry_matches_schema_registry() -> None:
    """仓储层登记的 11 张表与规范字段模型完全一致（不多不少）。"""
    assert set(NO_SCENARIO_TABLE_NAMES) == set(registry.NO_L2_TABLE_NAMES) | set(registry.NO_L3_TABLE_NAMES)
    assert len(NO_SCENARIO_TABLE_NAMES) == 11
    for name, row_cls in NO_SCENARIO_TABLES.items():
        assert row_cls.__tablename__ == name
        cols = [c.name for c in row_cls.__table__.columns]
        assert cols == ["id", "scenario_pk"] + [f.name for f in registry.get_table(name).fields]
