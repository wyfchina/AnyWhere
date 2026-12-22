"""P3.2 Slice C1 后端验收：产线班次阶梯（``production_shift_tiers``）Q8-A 入库。

覆盖范围：

- 汇总接口把该表从「已登记待入库」改为真实可编辑库表（无案例 CSV 映射）；
- 预览接口返回规范字段模型列与 ``line_id`` 外键候选（``reference_options`` / ``reference_items``）；
- 保存：默认值回填（``period_id`` 默认行）、主键冲突整批拒绝、ERROR 阻断且不写库、外键阻断、
  ``dry_run`` 不写库、该表不支持回写 CSV；
- 旧库三向验证：缺表时按需建表（只新增独立表）、删表后系统仍可用且既有 16 张表不受影响；
- 规则唯一来源：新增/调整的规则全部声明在 ``engine/schema_registry.py``，由统一校验服务执行。
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from engine import schema_registry as registry
from engine.storage.repository import (
    VALID_SCENARIO_TABLES,
    load_bundle_from_db,
    load_production_shift_tiers,
    sync_case_to_db,
)
from engine.validation_service import coerce_rows
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT_DIR / "cases"
CASE_ID = "sandbox_24w"
TABLE = "production_shift_tiers"


@pytest.fixture()
def tier_client(tmp_path: Path):
    case_copy = tmp_path / CASE_ID
    shutil.copytree(CASES_DIR / "examples" / CASE_ID, case_copy)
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
        scenarios = client.get(f"/api/projects/{CASE_ID}/scenarios").json()["scenarios"]
        scenario_id = scenarios[0]["scenario_id"]
        yield client, scenario_id, db_path


def _url(scenario_id: str, suffix: str = "") -> str:
    return f"/api/projects/{CASE_ID}/scenarios/{scenario_id}{suffix}"


def _summary(client: TestClient, scenario_id: str) -> dict[str, Any]:
    resp = client.get(_url(scenario_id, "/tables-summary"))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _entry(summary: dict[str, Any], table_name: str) -> dict[str, Any]:
    return next(item for item in summary["tables"] if item["table_name"] == table_name)


def _preview(client: TestClient, scenario_id: str) -> dict[str, Any]:
    resp = client.get(_url(scenario_id, f"/tables/{TABLE}"), params={"limit": 5000})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _put(client: TestClient, scenario_id: str, rows: list[dict[str, Any]], **kwargs: Any):
    payload: dict[str, Any] = {"rows": rows, "dry_run": False, "write_back_csv": False}
    payload.update(kwargs)
    return client.put(_url(scenario_id, f"/tables/{TABLE}"), json=payload)


def _issues(resp) -> list[dict[str, Any]]:
    return resp.json()["detail"]["report"]["issues"]


def _codes(resp) -> set[str]:
    return {issue["code"] for issue in _issues(resp)}


def _row(line_id: str = "LINE_SZ_1", period_id: str = "", **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"line_id": line_id, "period_id": period_id}
    row.update(overrides)
    return row


def _table_columns(db_path: Path) -> dict[str, list[str]]:
    with sqlite3.connect(db_path) as conn:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        out: dict[str, list[str]] = {}
        for name in names:
            out[name] = [r[1] for r in conn.execute(f"PRAGMA table_info({name})")]
        return out


def _table_row_counts(db_path: Path) -> dict[str, int]:
    with sqlite3.connect(db_path) as conn:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {name: int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]) for name in names}


# ---------------------------------------------------------------------------
# 汇总与预览
# ---------------------------------------------------------------------------
def test_summary_reports_shift_tiers_as_editable_table_without_csv(tier_client) -> None:
    client, scenario_id, _ = tier_client
    summary = _summary(client, scenario_id)

    item = _entry(summary, TABLE)
    assert item["in_registry"] is True
    assert item["db_editable"] is True
    assert item["row_count"] == 0
    assert item["locally_edited"] is False
    assert item["csv_sync_pending"] is False
    assert item["csv_file"] is None

    # 16 张主数据表不受影响，且该表不再出现在「已登记待入库」集合里
    for table_name in VALID_SCENARIO_TABLES:
        assert _entry(summary, table_name)["db_editable"] is True
    pending = {
        it["table_name"]
        for it in summary["tables"]
        if not it["db_editable"]
    }
    assert TABLE not in pending
    assert pending <= set(registry.list_table_names())


def test_preview_exposes_registry_schema_and_line_references(tier_client) -> None:
    client, scenario_id, db_path = tier_client
    data = _preview(client, scenario_id)

    rule = registry.get_table(TABLE)
    assert data["columns"] == [f.name for f in rule.fields]
    assert data["total_rows"] == 0
    assert data["rows"] == []
    assert data["csv_file"] == ""
    assert data["locally_edited"] is False
    assert all(col["in_registry"] is True for col in data["column_schema"])
    assert data["table_meta"]["key_fields"] == ["line_id", "period_id"]

    bundle = load_bundle_from_db(db_path, CASE_ID, scenario_id)
    lines = bundle.production_lines.set_index("line_id")
    expected = sorted(str(v).strip() for v in bundle.production_lines["line_id"].tolist())
    assert data["reference_options"]["line_id"] == expected
    assert [item["value"] for item in data["reference_items"]["line_id"]] == expected
    for item in data["reference_items"]["line_id"]:
        assert set(item) == {"value", "label", "badge"}
        assert item["label"] == str(lines.loc[item["value"], "line_name"]).strip()
        assert item["badge"] == str(lines.loc[item["value"], "factory_id"]).strip()


# ---------------------------------------------------------------------------
# 保存与校验
# ---------------------------------------------------------------------------
def test_save_applies_declared_defaults_and_persists(tier_client) -> None:
    client, scenario_id, db_path = tier_client
    resp = _put(
        client,
        scenario_id,
        [
            _row("LINE_SZ_1", ""),
            _row("LINE_TJ_1", "2027-01", season_code="PEAK", calibration_source="MEASURED", representative_weeks=3),
        ],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["valid"] is True
    assert body["saved"] is True
    assert body["row_count"] == 2
    assert body["locally_edited"] is False
    assert body["csv_sync_pending"] is False
    assert body["written_csv_path"] is None

    data = _preview(client, scenario_id)
    assert data["total_rows"] == 2
    by_key = {(r["line_id"], r["period_id"]): r for r in data["rows"]}

    default_row = by_key[("LINE_SZ_1", "DEFAULT")]
    assert default_row["base_shifts"] == 2
    assert default_row["max_shifts"] == 3
    assert default_row["hours_per_shift_month"] == 192.0
    assert default_row["calibrated_effective_cap_ratio"] == 0.94
    assert default_row["extra_shift_fixed_cost_cny_per_month"] == 28000.0
    assert default_row["max_overtime_hours_per_month"] == 60.0
    assert default_row["overtime_cost_cny_per_hour"] == 180.0
    assert default_row["subcontract_allowed"] is True
    assert default_row["subcontract_max_units_per_month"] == 0.0
    assert default_row["subcontract_premium_cny_per_unit"] == 30.0
    assert default_row["season_code"] is None
    assert default_row["calibration_source"] is None
    assert default_row["representative_weeks"] is None

    period_row = by_key[("LINE_TJ_1", "2027-01")]
    assert period_row["season_code"] == "PEAK"
    assert period_row["calibration_source"] == "MEASURED"
    assert period_row["representative_weeks"] == 3

    # 库内落盘口径与接口一致，汇总行数同步更新
    df = load_production_shift_tiers(db_path, CASE_ID, scenario_id)
    assert len(df) == 2
    assert _entry(_summary(client, scenario_id), TABLE)["row_count"] == 2


def test_duplicate_composite_key_rejects_whole_batch(tier_client) -> None:
    client, scenario_id, db_path = tier_client
    assert _put(client, scenario_id, [_row("LINE_SZ_1", "DEFAULT")]).status_code == 200

    resp = _put(
        client,
        scenario_id,
        [
            _row("LINE_SZ_2", "2027-02"),
            _row("LINE_SZ_1", ""),  # 留空按规范字段模型回填 DEFAULT
            _row("LINE_SZ_1", "DEFAULT"),  # 与上一行同键
        ],
    )
    assert resp.status_code == 422, resp.text
    assert "E_DUPLICATE_KEY" in _codes(resp)

    # 整批拒绝：既不新增 LINE_SZ_2/2027-02，也不改动既有行
    df = load_production_shift_tiers(db_path, CASE_ID, scenario_id)
    assert len(df) == 1
    assert df.iloc[0]["line_id"] == "LINE_SZ_1"
    assert df.iloc[0]["period_id"] == "DEFAULT"


@pytest.mark.parametrize(
    ("overrides", "expected_code"),
    [
        ({"base_shifts": 5}, "E_RANGE"),
        ({"base_shifts": 3, "max_shifts": 2}, "E_CROSS_FIELD"),
        ({"season_code": "SUMMER"}, "E_ENUM"),
        ({"calibration_source": "GUESSED"}, "E_ENUM"),
        ({"hours_per_shift_month": 0}, "E_RANGE"),
        ({"subcontract_allowed": "maybe"}, "E_TYPE"),
        ({"representative_weeks": -1}, "E_RANGE"),
        ({"line_id": ""}, "E_REQUIRED"),
    ],
)
def test_validation_errors_block_save_without_writing(tier_client, overrides, expected_code) -> None:
    client, scenario_id, db_path = tier_client
    assert _put(client, scenario_id, [_row("LINE_SZ_1", "DEFAULT")]).status_code == 200

    bad_row: dict[str, Any] = {"line_id": "LINE_SZ_2", "period_id": "2027-03"}
    bad_row.update(overrides)
    resp = _put(client, scenario_id, [bad_row])
    assert resp.status_code == 422, resp.text
    assert expected_code in _codes(resp)

    df = load_production_shift_tiers(db_path, CASE_ID, scenario_id)
    assert len(df) == 1
    assert df.iloc[0]["line_id"] == "LINE_SZ_1"


def test_unknown_line_id_is_blocked_by_foreign_key(tier_client) -> None:
    client, scenario_id, db_path = tier_client
    resp = _put(client, scenario_id, [_row("LINE_NOT_EXIST", "DEFAULT")])
    assert resp.status_code == 422, resp.text
    issues = _issues(resp)
    fk = [i for i in issues if i["code"] == "E_FK_NOT_FOUND"]
    assert fk and fk[0]["field"] == "line_id"
    assert fk[0]["row_index"] == 0
    assert len(load_production_shift_tiers(db_path, CASE_ID, scenario_id)) == 0


def test_dry_run_validates_without_writing(tier_client) -> None:
    client, scenario_id, db_path = tier_client
    resp = _put(client, scenario_id, [_row("LINE_SZ_1", "DEFAULT")], dry_run=True)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["valid"] is True
    assert body["saved"] is False
    assert body["dry_run"] is True
    assert len(load_production_shift_tiers(db_path, CASE_ID, scenario_id)) == 0


def test_write_back_csv_is_rejected_for_table_without_csv_mapping(tier_client) -> None:
    client, scenario_id, _ = tier_client
    resp = _put(client, scenario_id, [_row("LINE_SZ_1", "DEFAULT")], write_back_csv=True)
    assert resp.status_code == 400, resp.text
    assert "CSV" in resp.json()["detail"]


def test_unknown_table_still_returns_400(tier_client) -> None:
    client, scenario_id, _ = tier_client
    resp = client.get(_url(scenario_id, "/tables/no_such_table"))
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# 旧库三向验证：升级 / 回滚 / 重建
# ---------------------------------------------------------------------------
def test_missing_table_is_created_on_demand_without_touching_existing_tables(tier_client) -> None:
    client, scenario_id, db_path = tier_client
    before = _table_columns(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(f"DROP TABLE IF EXISTS {TABLE}")
        conn.commit()
    assert TABLE not in _table_columns(db_path)

    data = _preview(client, scenario_id)
    assert data["total_rows"] == 0

    after = _table_columns(db_path)
    assert TABLE in after
    for table_name in VALID_SCENARIO_TABLES:
        assert after[table_name] == before[table_name], table_name


def test_dropping_new_table_is_scoped_and_recoverable(tier_client) -> None:
    client, scenario_id, db_path = tier_client
    assert _put(client, scenario_id, [_row("LINE_SZ_1", "DEFAULT")]).status_code == 200
    counts_before = _table_row_counts(db_path)

    with sqlite3.connect(db_path) as conn:
        conn.execute(f"DROP TABLE {TABLE}")
        conn.commit()

    # 回滚：既有 16 张表数据不受影响，新表按需重建为空表
    data = _preview(client, scenario_id)
    assert data["total_rows"] == 0
    counts_after = _table_row_counts(db_path)
    for table_name in VALID_SCENARIO_TABLES:
        assert counts_after[table_name] == counts_before[table_name], table_name
    assert counts_after[TABLE] == 0

    # 重建后仍可正常写入
    assert _put(client, scenario_id, [_row("LINE_TJ_1", "DEFAULT")]).status_code == 200
    assert len(load_production_shift_tiers(db_path, CASE_ID, scenario_id)) == 1


# ---------------------------------------------------------------------------
# 规则唯一来源
# ---------------------------------------------------------------------------
def test_registry_declares_shift_tier_rules() -> None:
    rule = registry.get_table(TABLE)
    fields = rule.field_map()

    assert fields["line_id"].references == "production_lines.line_id"
    assert fields["subcontract_allowed"].dtype == "bool"
    assert fields["subcontract_allowed"].default is True
    cross = [(c.left, c.right) for c in rule.cross_field_rules]
    assert ("max_shifts", "base_shifts") in cross
    assert registry.get_table(TABLE).key_fields == ("line_id", "period_id")


def test_bool_dtype_accepts_true_false_and_rejects_other_values() -> None:
    df, report = coerce_rows(TABLE, [{"line_id": "L1", "subcontract_allowed": "TRUE"}], apply_defaults=True)
    assert report.blocking is False
    assert bool(df.iloc[0]["subcontract_allowed"]) is True

    _, bad = coerce_rows(TABLE, [{"line_id": "L1", "subcontract_allowed": "也许"}], apply_defaults=True)
    assert any(i.code == "E_TYPE" and i.field == "subcontract_allowed" for i in bad.issues)


def test_apply_defaults_is_opt_in_for_other_tables() -> None:
    """既有 16 张表不传 ``apply_defaults`` 时行为不变：可空字段留空仍为 None。"""
    rows = [{"site_id": "S1", "site_name": "站点", "site_type": "DC", "latitude": 1.0, "longitude": 2.0, "timezone": "UTC"}]
    df, report = coerce_rows("sites", rows)
    assert report.blocking is False
    assert df.iloc[0]["city"] is None
    assert pd.isna(df.iloc[0]["open_hours_json"])
