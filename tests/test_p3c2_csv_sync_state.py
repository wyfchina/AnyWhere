"""P3.2 Slice C2 后端验收：CSV 回写失败状态落库、如实返回与库内重试回写。

覆盖范围：
- 回写失败后「待同步」状态持久化到 ``scenario_csv_sync_states``（有行即待同步），
  汇总接口与预览接口如实返回 ``csv_sync_pending`` / ``csv_sync_error`` / ``csv_sync_attempts`` /
  ``csv_sync_last_attempt_at``，且跨进程（新建应用实例）不丢失；
- 成功回写、库内重试成功后状态清除；仅写库（不回写）不产生新尝试但保留既有状态；
- 校验阻断（422）与 dry-run 不得写入或改动状态，也不得改动案例 CSV；
- ``POST .../tables/{table}/csv-resync``：从工程库当前数据重新回写案例 CSV（不改库内数据），
  无待同步差异返回 409，Q8-A 独立表与未知表返回 400，失败时次数递增且错误文本更新；
- 零 DDL：既有库表建表 SQL 与行数不变（仅新增独立表）。
"""

from __future__ import annotations

import copy
import os
import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from engine.storage.repository import (
    VALID_SCENARIO_TABLES,
    get_csv_sync_states,
    get_locally_edited_tables,
    sync_case_to_db,
)
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT_DIR / "cases"
CASE_ID = "sandbox_24w"
STATE_TABLE = "scenario_csv_sync_states"


def _make_cfg(tmp_path: Path, db_path: Path) -> AppConfig:
    return AppConfig(
        root_dir=tmp_path,
        project_db=db_path,
        cases_dir=tmp_path,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "ui_dist_missing",
        auto_bootstrap=False,
    )


@pytest.fixture()
def studio_ctx(tmp_path: Path):
    case_copy = tmp_path / CASE_ID
    shutil.copytree(CASES_DIR / "examples" / CASE_ID, case_copy)
    db_path = tmp_path / "project.sqlite"
    sync_case_to_db(case_copy, db_path)
    with TestClient(create_app(_make_cfg(tmp_path, db_path))) as client:
        scenarios = client.get(f"/api/projects/{CASE_ID}/scenarios").json()["scenarios"]
        yield SimpleNamespace(
            client=client,
            scenario_id=scenarios[0]["scenario_id"],
            db_path=db_path,
            tmp_path=tmp_path,
            case_copy=case_copy,
        )


def _table_url(ctx: SimpleNamespace, table_name: str) -> str:
    return f"/api/projects/{CASE_ID}/scenarios/{ctx.scenario_id}/tables/{table_name}"


def _summary_entry(ctx: SimpleNamespace, table_name: str) -> dict[str, Any]:
    resp = ctx.client.get(f"/api/projects/{CASE_ID}/scenarios/{ctx.scenario_id}/tables-summary")
    assert resp.status_code == 200, resp.text
    return next(item for item in resp.json()["tables"] if item["table_name"] == table_name)


def _rows(ctx: SimpleNamespace, table_name: str) -> list[dict[str, Any]]:
    resp = ctx.client.get(f"{_table_url(ctx, table_name)}?limit=5000")
    assert resp.status_code == 200, resp.text
    return resp.json()["rows"]


def _csv_path(ctx: SimpleNamespace, table_name: str, csv_name: str) -> Path:
    projects = ctx.client.get("/api/projects").json()["projects"]
    case_dir = next(p["case_dir"] for p in projects if p["project_id"] == CASE_ID)
    return Path(case_dir) / "base" / csv_name


def _snapshot(db_path: Path) -> dict[str, tuple[str, int]]:
    """库表建表 SQL 与行数快照（用于零 DDL 核对）。"""
    con = sqlite3.connect(db_path)
    try:
        out: dict[str, tuple[str, int]] = {}
        for name, sql in con.execute("select name, sql from sqlite_master where type='table'").fetchall():
            if str(name).startswith("sqlite_"):
                continue
            count = con.execute(f'select count(*) from "{name}"').fetchone()[0]
            out[str(name)] = (str(sql or ""), int(count))
        return out
    finally:
        con.close()


def _boom_replace(src, dst) -> None:  # noqa: ANN001 - 注入原子替换失败
    raise OSError("injected replace failure")


def _fail_write(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "replace", _boom_replace)


# ---------------------------------------------------------------------------
# 1. 状态落库与如实返回
# ---------------------------------------------------------------------------
def test_write_failure_persists_state_and_endpoints_report_it(studio_ctx, monkeypatch) -> None:
    ctx = studio_ctx
    url = _table_url(ctx, "demand_orders")
    rows = _rows(ctx, "demand_orders")
    csv_file = _csv_path(ctx, "demand_orders", "customer_demand_orders.csv")
    csv_before = csv_file.read_bytes()
    rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0

    _fail_write(monkeypatch)
    saved = ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    monkeypatch.undo()

    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["saved"] is True
    assert body["written_csv_path"] is None
    assert body["csv_sync_pending"] is True
    assert body["csv_sync_error"] and "CSV 待同步" in body["csv_sync_error"]
    assert csv_file.read_bytes() == csv_before  # 原子写盘失败，CSV 保持旧内容

    # 落库状态：有行即待同步，次数为 1
    states = get_csv_sync_states(ctx.db_path, CASE_ID, ctx.scenario_id)
    assert set(states) == {"demand_orders"}
    assert states["demand_orders"]["attempt_count"] == 1
    assert states["demand_orders"]["last_attempt_at"]
    assert "CSV 待同步" in (states["demand_orders"]["error"] or "")

    # 汇总接口如实返回
    entry = _summary_entry(ctx, "demand_orders")
    assert entry["csv_sync_pending"] is True
    assert entry["csv_sync_error"] and "CSV 待同步" in entry["csv_sync_error"]
    assert entry["csv_sync_attempts"] == 1
    assert entry["csv_sync_last_attempt_at"]
    # 其他表不受影响
    other = _summary_entry(ctx, "sites")
    assert other["csv_sync_pending"] is False
    assert other["csv_sync_attempts"] == 0

    # 预览接口同样如实返回
    preview = ctx.client.get(f"{url}?limit=1").json()
    assert preview["csv_sync_pending"] is True
    assert preview["csv_sync_attempts"] == 1
    assert preview["csv_sync_error"]


def test_state_survives_new_application_instance(studio_ctx, monkeypatch) -> None:
    """跨进程/交接：新建应用实例（同一工程库与案例目录）仍能看到待同步状态。"""
    ctx = studio_ctx
    url = _table_url(ctx, "demand_orders")
    rows = _rows(ctx, "demand_orders")
    rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0

    _fail_write(monkeypatch)
    assert ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True}).status_code == 200
    monkeypatch.undo()

    with TestClient(create_app(_make_cfg(ctx.tmp_path, ctx.db_path))) as fresh:
        resp = fresh.get(f"/api/projects/{CASE_ID}/scenarios/{ctx.scenario_id}/tables-summary")
        assert resp.status_code == 200, resp.text
        entry = next(i for i in resp.json()["tables"] if i["table_name"] == "demand_orders")
        assert entry["csv_sync_pending"] is True
        assert entry["csv_sync_attempts"] == 1
        assert entry["csv_sync_error"]


def test_save_without_write_back_keeps_existing_state(studio_ctx, monkeypatch) -> None:
    ctx = studio_ctx
    url = _table_url(ctx, "demand_orders")
    rows = _rows(ctx, "demand_orders")
    rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0

    _fail_write(monkeypatch)
    assert ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True}).status_code == 200
    monkeypatch.undo()

    rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0
    again = ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": False})
    assert again.status_code == 200, again.text
    body = again.json()
    assert body["saved"] is True
    # 未尝试回写：不得新增尝试次数，但既有待同步状态如实保留
    assert body["csv_sync_pending"] is True
    assert body["csv_sync_error"] and "CSV 待同步" in body["csv_sync_error"]
    states = get_csv_sync_states(ctx.db_path, CASE_ID, ctx.scenario_id)
    assert states["demand_orders"]["attempt_count"] == 1


def test_successful_write_back_clears_state(studio_ctx, monkeypatch) -> None:
    ctx = studio_ctx
    url = _table_url(ctx, "demand_orders")
    rows = _rows(ctx, "demand_orders")
    rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0

    _fail_write(monkeypatch)
    assert ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True}).status_code == 200
    monkeypatch.undo()
    assert _summary_entry(ctx, "demand_orders")["csv_sync_pending"] is True

    replay = ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
    assert replay.status_code == 200, replay.text
    assert replay.json()["csv_sync_pending"] is False
    assert replay.json()["locally_edited"] is False

    entry = _summary_entry(ctx, "demand_orders")
    assert entry["csv_sync_pending"] is False
    assert entry["csv_sync_error"] is None
    assert entry["csv_sync_attempts"] == 0
    assert entry["csv_sync_last_attempt_at"] is None
    assert get_csv_sync_states(ctx.db_path, CASE_ID, ctx.scenario_id) == {}


# ---------------------------------------------------------------------------
# 2. 库内重试回写接口
# ---------------------------------------------------------------------------
def test_resync_from_db_recovers_without_draft(studio_ctx, monkeypatch) -> None:
    """交接场景：无需原草稿，直接用工程库当前数据重新回写 CSV 并清除状态。"""
    ctx = studio_ctx
    url = _table_url(ctx, "demand_orders")
    rows = _rows(ctx, "demand_orders")
    csv_file = _csv_path(ctx, "demand_orders", "customer_demand_orders.csv")
    new_qty = float(rows[0]["order_qty"]) + 5.0
    rows[0]["order_qty"] = new_qty

    _fail_write(monkeypatch)
    assert ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True}).status_code == 200
    monkeypatch.undo()
    assert "demand_orders" in get_locally_edited_tables(ctx.db_path, CASE_ID, ctx.scenario_id)

    resync = ctx.client.post(f"{url}/csv-resync")
    assert resync.status_code == 200, resync.text
    body = resync.json()
    assert body["saved"] is False  # 不改动工程库业务数据
    assert body["written_csv_path"]
    assert body["locally_edited"] is False
    assert body["csv_sync_pending"] is False
    assert body["csv_sync_error"] is None

    # CSV 与工程库一致，且未登记列保留
    after = pd.read_csv(csv_file, dtype=str, keep_default_na=False)
    edited = after[after["trace_id"] == rows[0]["trace_id"]]
    assert float(edited["order_qty"].iloc[0]) == pytest.approx(new_qty)
    assert "demand_wave" in after.columns

    entry = _summary_entry(ctx, "demand_orders")
    assert entry["csv_sync_pending"] is False
    assert entry["locally_edited"] is False
    assert get_csv_sync_states(ctx.db_path, CASE_ID, ctx.scenario_id) == {}


def test_resync_failure_increments_attempts_and_updates_error(studio_ctx, monkeypatch) -> None:
    ctx = studio_ctx
    url = _table_url(ctx, "demand_orders")
    rows = _rows(ctx, "demand_orders")
    rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0

    _fail_write(monkeypatch)
    assert ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True}).status_code == 200
    resync = ctx.client.post(f"{url}/csv-resync")
    monkeypatch.undo()

    assert resync.status_code == 200, resync.text
    body = resync.json()
    assert body["written_csv_path"] is None
    assert body["csv_sync_pending"] is True
    assert body["csv_sync_error"] and "工程库未变但 CSV 待同步" in body["csv_sync_error"]

    states = get_csv_sync_states(ctx.db_path, CASE_ID, ctx.scenario_id)
    assert states["demand_orders"]["attempt_count"] == 2
    entry = _summary_entry(ctx, "demand_orders")
    assert entry["csv_sync_attempts"] == 2


def test_resync_allowed_for_marker_only_table(studio_ctx) -> None:
    """仅「库内已改、CSV 未回写」（无失败状态）时也允许重新同步。"""
    ctx = studio_ctx
    url = _table_url(ctx, "sites")
    rows = _rows(ctx, "sites")
    rows[0]["site_name"] = str(rows[0]["site_name"]) + "-改"
    saved = ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": False})
    assert saved.status_code == 200, saved.text
    assert saved.json()["locally_edited"] is True
    assert saved.json()["csv_sync_pending"] is False

    resync = ctx.client.post(f"{url}/csv-resync")
    assert resync.status_code == 200, resync.text
    assert resync.json()["locally_edited"] is False
    assert _summary_entry(ctx, "sites")["locally_edited"] is False


def test_resync_rejected_without_divergence(studio_ctx) -> None:
    ctx = studio_ctx
    resp = ctx.client.post(f"{_table_url(ctx, 'products')}/csv-resync")
    assert resp.status_code == 409, resp.text
    assert "没有待同步差异" in resp.json()["detail"]


def test_resync_rejects_q8a_and_unknown_tables(studio_ctx) -> None:
    ctx = studio_ctx
    q8a = ctx.client.post(f"{_table_url(ctx, 'production_shift_tiers')}/csv-resync")
    assert q8a.status_code == 400, q8a.text
    assert "无案例 CSV 映射" in q8a.json()["detail"]

    unknown = ctx.client.post(f"{_table_url(ctx, 'no_such_table')}/csv-resync")
    assert unknown.status_code == 400, unknown.text
    assert "未知表名" in unknown.json()["detail"]


# ---------------------------------------------------------------------------
# 3. 阻断与 dry-run 不得改动状态
# ---------------------------------------------------------------------------
def _valid_policy_edit(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows[0]["safety_stock_s"] = float(rows[0]["safety_stock_s"]) + 1.0
    rows[0]["target_max_S"] = max(float(rows[0]["target_max_S"]), float(rows[0]["safety_stock_s"]) + 10.0)
    return rows


def test_blocked_save_and_dry_run_do_not_touch_state(studio_ctx, monkeypatch) -> None:
    ctx = studio_ctx
    url = _table_url(ctx, "inventory_policies")
    rows = _valid_policy_edit(_rows(ctx, "inventory_policies"))
    csv_file = _csv_path(ctx, "inventory_policies", "inventory_policies.csv")

    _fail_write(monkeypatch)
    assert ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True}).status_code == 200
    monkeypatch.undo()
    csv_after_failure = csv_file.read_bytes()
    assert get_csv_sync_states(ctx.db_path, CASE_ID, ctx.scenario_id)["inventory_policies"]["attempt_count"] == 1

    # 阻断：s > S 跨字段错误 → 422，状态与 CSV 均不变
    bad = copy.deepcopy(rows)
    bad[0]["safety_stock_s"] = 999999.0
    bad[0]["target_max_S"] = 10.0
    blocked = ctx.client.put(url, json={"rows": bad, "dry_run": False, "write_back_csv": True})
    assert blocked.status_code == 422, blocked.text
    assert get_csv_sync_states(ctx.db_path, CASE_ID, ctx.scenario_id)["inventory_policies"]["attempt_count"] == 1
    assert csv_file.read_bytes() == csv_after_failure

    # dry-run：不得写盘、不得新增尝试次数；响应按持久化状态如实返回
    dry = ctx.client.put(url, json={"rows": rows, "dry_run": True, "write_back_csv": True})
    assert dry.status_code == 200, dry.text
    assert dry.json()["dry_run"] is True
    assert dry.json()["csv_sync_pending"] is True
    assert get_csv_sync_states(ctx.db_path, CASE_ID, ctx.scenario_id)["inventory_policies"]["attempt_count"] == 1
    assert csv_file.read_bytes() == csv_after_failure


# ---------------------------------------------------------------------------
# 4. 零 DDL：既有库表不变，仅新增独立表
# ---------------------------------------------------------------------------
def test_zero_ddl_on_existing_tables(studio_ctx, monkeypatch) -> None:
    ctx = studio_ctx
    url = _table_url(ctx, "demand_orders")
    rows = _rows(ctx, "demand_orders")
    rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0

    before = _snapshot(ctx.db_path)
    # 新表由 ORM 元数据按需创建（create_all 只建缺表、不改既有表列）
    assert STATE_TABLE in before
    con = sqlite3.connect(ctx.db_path)
    try:
        cols = [row[1] for row in con.execute(f'PRAGMA table_info("{STATE_TABLE}")').fetchall()]
    finally:
        con.close()
    assert cols == [
        "id",
        "scenario_pk",
        "table_name",
        "error_text",
        "attempt_count",
        "first_failed_at",
        "last_attempt_at",
    ]

    _fail_write(monkeypatch)
    assert ctx.client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True}).status_code == 200
    monkeypatch.undo()
    assert ctx.client.post(f"{url}/csv-resync").status_code == 200

    after = _snapshot(ctx.db_path)
    assert STATE_TABLE in after  # 新增独立表
    for name, (sql, count) in before.items():
        assert name in after, name
        assert after[name][0] == sql, f"既有表 {name} 的建表 SQL 被改动"
        if name == "scenario_table_edits":
            continue  # 标记行随回写清除属预期
        assert after[name][1] == count, f"既有表 {name} 行数变化"

    # 16 张主数据表在汇总中仍全部可编辑
    summary = ctx.client.get(
        f"/api/projects/{CASE_ID}/scenarios/{ctx.scenario_id}/tables-summary"
    ).json()
    names = [item["table_name"] for item in summary["tables"]]
    for table_name in VALID_SCENARIO_TABLES:
        assert names.count(table_name) == 1, table_name
