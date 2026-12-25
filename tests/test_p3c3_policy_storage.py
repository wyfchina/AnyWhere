"""P3.2 Slice C3-1 后端验收：库存策略扩展落库与旧 s 迁移（零 DDL）。

覆盖范围：
- 新增 4 张独立表（策略库模板 / 作用域分配 / 每行扩展 / 运行快照），既有 16 张表建表 SQL 与行数不变；
- 迁移口径：旧 ``safety_stock_s`` 归位为再订货点（来源 ``migrated``、值仍留基础行）、安全库存缺省 0
  并标记 ``migrated_unconfirmed``、策略类型留空表示继承、独立批量留空表示推导值；
- 迁移幂等、保留用户已录入的扩展行、覆盖新增组合、保留无基础行的孤儿扩展行（不静默删除）；
- 唯一约束：扩展行 / 分配行 / 模板版本；分配行 ``enabled`` 默认关闭（Q2）；
- 运行快照写入与覆盖、缺失返回 ``None``；
- 迁移不改变引擎输入（``load_bundle_from_db`` 的 16 张表逐表一致），也不改变 ``tables-summary`` 契约；
- 枚举与来源标记唯一来源为 ``engine/schema_registry.py``。
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from engine import schema_registry as registry
from engine.des.contracts import DesConfig
from engine.storage.models import (
    InventoryPolicyAssignmentRow,
    InventoryPolicyExtensionRow,
    InventoryPolicyTemplateRow,
    ScenarioRow,
)
from engine.storage.repository import (
    VALID_SCENARIO_TABLES,
    get_inventory_policy_assignments,
    get_run_policy_snapshot,
    init_project_db,
    load_bundle_from_db,
    load_inventory_policy_extensions,
    load_inventory_policy_templates,
    migrate_inventory_policy_extensions,
    save_run_policy_snapshot,
    sync_case_to_db,
)
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
CASE_DIR = ROOT_DIR / "cases" / "benchmarks" / "bm_t1_single_chain"
NEW_TABLES: tuple[str, ...] = (
    "inventory_policy_templates",
    "inventory_policy_assignments",
    "inventory_policy_extensions",
    "run_policy_snapshots",
)


@pytest.fixture()
def policy_db(tmp_path: Path) -> SimpleNamespace:
    case_copy = tmp_path / CASE_DIR.name
    shutil.copytree(CASE_DIR, case_copy)
    db_path = tmp_path / "project.sqlite"
    res = sync_case_to_db(case_copy, db_path)
    return SimpleNamespace(
        db_path=db_path,
        case_copy=case_copy,
        project_id=str(res["project_id"]),
        scenario_id=str(res["scenarios"][0]),
        tmp_path=tmp_path,
    )


def _table_names(db_path: Path) -> set[str]:
    con = sqlite3.connect(db_path)
    try:
        return {
            str(row[0])
            for row in con.execute(
                "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
            )
        }
    finally:
        con.close()


def _snapshot(db_path: Path, names: Iterable[str]) -> dict[str, tuple[str, int]]:
    """库表建表 SQL 与行数快照（用于零 DDL 核对）。"""
    con = sqlite3.connect(db_path)
    try:
        out: dict[str, tuple[str, int]] = {}
        for name in names:
            sql_row = con.execute(
                "select sql from sqlite_master where type='table' and name=?", (name,)
            ).fetchone()
            count = con.execute(f'select count(*) from "{name}"').fetchone()[0]
            out[name] = (str(sql_row[0] or ""), int(count))
        return out
    finally:
        con.close()


def _rows(db_path: Path, table: str) -> list[tuple]:
    con = sqlite3.connect(db_path)
    try:
        return con.execute(f'select * from "{table}" order by 1, 2, 3').fetchall()
    finally:
        con.close()


def _exec(db_path: Path, sql: str) -> None:
    con = sqlite3.connect(db_path)
    try:
        con.execute(sql)
        con.commit()
    finally:
        con.close()


def _drop_tables(db_path: Path, names: Iterable[str]) -> None:
    for name in names:
        _exec(db_path, f'drop table if exists "{name}"')


def _extensions(policy_db: SimpleNamespace) -> pd.DataFrame:
    return load_inventory_policy_extensions(
        policy_db.db_path, policy_db.project_id, policy_db.scenario_id
    )


def _make_cfg(policy_db: SimpleNamespace) -> AppConfig:
    tmp_path = policy_db.tmp_path
    return AppConfig(
        root_dir=tmp_path,
        project_db=policy_db.db_path,
        cases_dir=tmp_path,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "ui_dist_missing",
        auto_bootstrap=False,
    )


# ---------------------------------------------------------------------------
# 1. 零 DDL：升级只新增独立表，既有 16 张表建表 SQL 与数据不变
# ---------------------------------------------------------------------------
def test_upgrade_adds_only_new_tables_and_keeps_existing_ones(policy_db) -> None:
    db = policy_db.db_path
    before = _snapshot(db, VALID_SCENARIO_TABLES)
    policy_rows_before = _rows(db, "inventory_policies")
    assert set(NEW_TABLES) <= _table_names(db)

    # 模拟旧库升级：删掉 4 张新表后由建表 + 迁移补回
    _drop_tables(db, NEW_TABLES)
    assert set(NEW_TABLES).isdisjoint(_table_names(db))
    init_project_db(db).dispose()
    res = migrate_inventory_policy_extensions(db)

    assert set(NEW_TABLES) <= _table_names(db)
    assert _snapshot(db, VALID_SCENARIO_TABLES) == before
    assert _rows(db, "inventory_policies") == policy_rows_before
    assert res["created"] == len(policy_rows_before)


# ---------------------------------------------------------------------------
# 2. 迁移口径与来源标记
# ---------------------------------------------------------------------------
def test_migration_marks_sources_and_keeps_legacy_values(policy_db) -> None:
    df = _extensions(policy_db)
    csv_df = pd.read_csv(policy_db.case_copy / "base" / "inventory_policies.csv")
    expected = {
        (str(r.facility_id), str(r.sku_id)): (float(r.safety_stock_s), float(r.target_max_S))
        for r in csv_df.itertuples()
    }
    assert len(df) == len(expected)
    assert set(zip(df["facility_id"], df["sku_id"])) == set(expected)

    assert df["policy_type"].isna().all()
    assert set(df["policy_source"]) == {registry.INHERITED_POLICY_SOURCE}
    assert df["review_mode"].isna().all()
    assert df["review_period_days"].isna().all()
    assert df["reorder_point"].isna().all()
    assert set(df["reorder_point_source"]) == {registry.MIGRATED_REORDER_POINT_SOURCE}
    assert (df["safety_stock"] == 0.0).all()
    assert set(df["safety_stock_source"]) == {registry.MIGRATED_SAFETY_STOCK_SOURCE}
    assert df["order_qty"].isna().all()
    assert set(df["order_qty_source"]) == {registry.DERIVED_ORDER_QTY_SOURCE}

    # 基础行旧 s / S 未被改写（值仍留在既有 7 列）
    con = sqlite3.connect(policy_db.db_path)
    try:
        base_rows = con.execute(
            "select facility_id, sku_id, safety_stock_s, target_max_S from inventory_policies"
        ).fetchall()
    finally:
        con.close()
    assert {(str(f), str(s)): (float(ss), float(ss2)) for f, s, ss, ss2 in base_rows} == expected


# ---------------------------------------------------------------------------
# 3. 幂等与保留用户录入
# ---------------------------------------------------------------------------
def test_migration_is_idempotent_and_preserves_user_edits(policy_db) -> None:
    db = policy_db.db_path
    assert migrate_inventory_policy_extensions(db)["created"] == 0  # 同步路径已补齐

    _exec(
        db,
        "update inventory_policy_extensions set policy_type='rq', policy_source='user_entered',"
        " reorder_point=20.0, reorder_point_source='user_entered',"
        " safety_stock=15.0, safety_stock_source='user_entered',"
        " order_qty=25.0, order_qty_source='user_entered'"
        " where facility_id='DC_01' and sku_id='FG_A'",
    )
    assert migrate_inventory_policy_extensions(db)["created"] == 0

    df = _extensions(policy_db)
    row = df[(df["facility_id"] == "DC_01") & (df["sku_id"] == "FG_A")].iloc[0]
    assert row["policy_type"] == "rq"
    assert row["policy_source"] == "user_entered"
    assert float(row["reorder_point"]) == 20.0
    assert row["reorder_point_source"] == "user_entered"
    assert float(row["safety_stock"]) == 15.0
    assert row["safety_stock_source"] == "user_entered"
    assert float(row["order_qty"]) == 25.0
    assert row["order_qty_source"] == "user_entered"


# ---------------------------------------------------------------------------
# 4. 覆盖新增组合、保留孤儿扩展行
# ---------------------------------------------------------------------------
def test_backfill_covers_new_pairs_and_keeps_orphans(policy_db) -> None:
    db = policy_db.db_path
    _exec(db, "delete from inventory_policy_extensions where facility_id='DC_01' and sku_id='FG_A'")
    _exec(
        db,
        "insert into inventory_policies (scenario_pk, facility_id, sku_id, initial_on_hand,"
        " safety_stock_s, target_max_S, annual_holding_rate, stockout_penalty_cny_per_unit)"
        " select scenario_pk, 'DC_02', 'FG_A', 10.0, 5.0, 20.0, 0.18, 50.0"
        " from inventory_policies limit 1",
    )
    _exec(db, "delete from inventory_policies where facility_id='PLT_01' and sku_id='RM_01'")

    res = migrate_inventory_policy_extensions(db)
    assert res["created"] == 2  # 重建 DC_01×FG_A + 新增 DC_02×FG_A

    df = _extensions(policy_db)
    keys = set(zip(df["facility_id"], df["sku_id"]))
    assert ("DC_01", "FG_A") in keys
    assert ("DC_02", "FG_A") in keys
    assert ("PLT_01", "RM_01") in keys  # 孤儿扩展行保留，不静默删除


# ---------------------------------------------------------------------------
# 5. 唯一约束与默认值
# ---------------------------------------------------------------------------
def test_unique_constraints_reject_duplicates(policy_db) -> None:
    engine = init_project_db(policy_db.db_path)
    try:
        with Session(engine) as session:
            spk = int(session.scalar(select(ScenarioRow.id)))

            session.add(
                InventoryPolicyExtensionRow(scenario_pk=spk, facility_id="DC_01", sku_id="FG_A")
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            session.add(
                InventoryPolicyAssignmentRow(
                    scenario_pk=spk, scope="global_default", facility_id=""
                )
            )
            session.commit()
            session.add(
                InventoryPolicyAssignmentRow(
                    scenario_pk=spk, scope="global_default", facility_id=""
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            session.add(
                InventoryPolicyTemplateRow(
                    project_id=policy_db.project_id, template_code="T1", version=1
                )
            )
            session.commit()
            session.add(
                InventoryPolicyTemplateRow(
                    project_id=policy_db.project_id, template_code="T1", version=1
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    finally:
        engine.dispose()


def test_assignments_default_to_disabled_and_are_readable(policy_db) -> None:
    engine = init_project_db(policy_db.db_path)
    try:
        with Session(engine) as session:
            spk = int(session.scalar(select(ScenarioRow.id)))
            session.add(
                InventoryPolicyAssignmentRow(
                    scenario_pk=spk,
                    scope="global_default",
                    facility_id="",
                    reorder_point=10.0,
                    order_up_to_S=30.0,
                )
            )
            session.add(
                InventoryPolicyAssignmentRow(
                    scenario_pk=spk,
                    scope="site_default",
                    facility_id="DC_01",
                    reorder_point=20.0,
                    order_up_to_S=60.0,
                )
            )
            session.commit()
    finally:
        engine.dispose()

    rows = get_inventory_policy_assignments(
        policy_db.db_path, policy_db.project_id, policy_db.scenario_id
    )
    assert len(rows) == 2
    assert all(row["enabled"] is False for row in rows)  # Q2：全局/站点默认默认关闭
    assert {row["scope"] for row in rows} <= set(registry.INVENTORY_ASSIGNMENT_SCOPES)
    by_scope = {row["scope"]: row for row in rows}
    assert by_scope["global_default"]["facility_id"] == ""
    assert float(by_scope["site_default"]["order_up_to_S"]) == 60.0


def test_template_versions_are_readable_in_order(policy_db) -> None:
    engine = init_project_db(policy_db.db_path)
    try:
        with Session(engine) as session:
            session.add(
                InventoryPolicyTemplateRow(
                    project_id=policy_db.project_id,
                    template_code="T1",
                    version=1,
                    is_current=False,
                    template_name="旧版",
                    policy_type="ss",
                    reorder_point=10.0,
                    order_up_to_S=30.0,
                )
            )
            session.add(
                InventoryPolicyTemplateRow(
                    project_id=policy_db.project_id,
                    template_code="T1",
                    version=2,
                    is_current=True,
                    template_name="新版",
                    policy_type="ss",
                    reorder_point=12.0,
                    order_up_to_S=40.0,
                )
            )
            session.commit()
    finally:
        engine.dispose()

    rows = load_inventory_policy_templates(policy_db.db_path, policy_db.project_id)
    assert [row["version"] for row in rows] == [1, 2]
    assert [row["is_current"] for row in rows] == [False, True]
    assert rows[1]["template_name"] == "新版"


# ---------------------------------------------------------------------------
# 6. 运行快照
# ---------------------------------------------------------------------------
def test_run_policy_snapshot_upsert_and_missing(policy_db) -> None:
    db = policy_db.db_path
    assert get_run_policy_snapshot(db, "RUN_1") is None

    save_run_policy_snapshot(
        db,
        run_id="RUN_1",
        project_id=policy_db.project_id,
        scenario_id=policy_db.scenario_id,
        snapshot={"combos": [{"facility_id": "DC_01", "sku_id": "FG_A", "source": "run_fallback"}]},
        template_versions={"T1": 2},
    )
    got = get_run_policy_snapshot(db, "RUN_1")
    assert got is not None
    assert got["snapshot"]["combos"][0]["source"] == "run_fallback"
    assert got["template_versions"] == {"T1": 2}

    save_run_policy_snapshot(
        db,
        run_id="RUN_1",
        project_id=policy_db.project_id,
        scenario_id=policy_db.scenario_id,
        snapshot={"combos": []},
        template_versions={},
    )
    con = sqlite3.connect(db)
    try:
        count = con.execute("select count(*) from run_policy_snapshots").fetchone()[0]
    finally:
        con.close()
    assert count == 1
    updated = get_run_policy_snapshot(db, "RUN_1")
    assert updated is not None
    assert updated["snapshot"] == {"combos": []}
    assert updated["template_versions"] == {}


# ---------------------------------------------------------------------------
# 7. 规则唯一来源、引擎输入与接口契约不变
# ---------------------------------------------------------------------------
def test_registry_is_single_source_of_markers() -> None:
    assert set(registry.INVENTORY_POLICY_TYPES) == {"ss", "rq", "dos"}
    assert DesConfig().replenishment_policy in registry.INVENTORY_POLICY_TYPES
    assert set(registry.INVENTORY_REVIEW_MODES) == {"continuous", "periodic"}
    assert set(registry.INVENTORY_ASSIGNMENT_SCOPES) == {
        "run_fallback",
        "global_default",
        "site_default",
    }
    for marker in (
        registry.MIGRATED_REORDER_POINT_SOURCE,
        registry.MIGRATED_SAFETY_STOCK_SOURCE,
        registry.DERIVED_ORDER_QTY_SOURCE,
        registry.INHERITED_POLICY_SOURCE,
    ):
        assert marker in registry.INVENTORY_VALUE_SOURCES
    # NO-First Phase 2 / 2.0-a：库存策略配置表已补登记字段级规则；运行快照表仍不登记
    for name in NEW_TABLES:
        if name == "run_policy_snapshots":
            assert not registry.has_table(name)
        else:
            assert registry.has_table(name)
    assert registry.get_field("inventory_policy_extensions", "policy_type").enum == (
        registry.INVENTORY_POLICY_TYPES
    )
    assert registry.get_field("inventory_policy_assignments", "scope").enum == (
        registry.INVENTORY_ASSIGNMENT_SCOPES
    )
    assert registry.get_field("inventory_policy_extensions", "safety_stock_source").enum == (
        registry.INVENTORY_VALUE_SOURCES
    )


def test_bundle_inputs_are_identical_before_and_after_migration(policy_db) -> None:
    db = policy_db.db_path
    _exec(db, "delete from inventory_policy_extensions")
    before = load_bundle_from_db(db, policy_db.project_id, policy_db.scenario_id)
    assert len(_extensions(policy_db)) == 0

    assert migrate_inventory_policy_extensions(db)["created"] == 2
    after = load_bundle_from_db(db, policy_db.project_id, policy_db.scenario_id)

    for name in VALID_SCENARIO_TABLES:
        pd.testing.assert_frame_equal(getattr(before, name), getattr(after, name))
    assert len(_extensions(policy_db)) == 2


def test_app_startup_migrates_existing_db_and_summary_contract_unchanged(policy_db) -> None:
    db = policy_db.db_path
    _exec(db, "delete from inventory_policy_extensions")
    with TestClient(create_app(_make_cfg(policy_db))) as client:
        resp = client.get(
            f"/api/projects/{policy_db.project_id}/scenarios/{policy_db.scenario_id}/tables-summary"
        )
        assert resp.status_code == 200, resp.text
        names = {item["table_name"] for item in resp.json()["tables"]}
    assert set(NEW_TABLES).isdisjoint(names)
    assert len(_extensions(policy_db)) == 2
