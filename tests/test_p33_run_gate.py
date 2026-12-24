"""P3.3 运行前输入硬门禁验收：Q8-A 新表、确认接口、全部运行入口硬阻断与零绕过。

覆盖范围：
- Q8-A：只新增 ``scenario_confirmations``，既有表 DDL 与数据不变；旧库升级 / 回滚 / 重建三向验证；
- 确认接口：干净数据可确认；存在 ERROR（422）或 CSV 待同步（409）时拒绝确认；
- 运行入口：未确认（409）、确认之后被修改（409）、存在 ERROR（422）一律阻断，并附单元格级报告；
- 零绕过：请求体或查询串里的 ``skip_gate`` / ``force`` 等参数一律不参与判定；
- 输入快照哈希：行序无关，覆盖 16 张主数据表、班次阶梯、库存策略配置与情景参数。
"""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.run_gate import compute_input_data_hash, confirm_scenario_inputs, evaluate_run_gate
from engine.storage.models import (
    InventoryPolicyExtensionRow,
    ScenarioCsvSyncStateRow,
    ScenarioRow,
    SiteRow,
)
from engine.storage.repository import (
    get_scenario_confirmation,
    init_project_db,
    load_bundle_from_db,
    save_scenario_confirmation,
    sync_case_to_db,
    update_production_shift_tiers_in_db,
    update_scenario_table_in_db,
)
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT_DIR / "cases"
CASE_ID = "sandbox_24w"
SCENARIO_ID = "Anylo_Sandbox_24W_SIM"
SECOND_SCENARIO_ID = "Anylo_Sandbox_24W_Mitigation"

_DES_RUN_PAYLOAD: dict[str, Any] = {
    "project_id": CASE_ID,
    "scenario_id": SCENARIO_ID,
    "config": {"n_replications": 1, "base_seed": 42, "parallel_mode": "serial"},
    "persist_to_db": False,
}

#: 必须挂硬门禁的全部运行入口（请求体只需通过 Pydantic 校验，门禁在业务逻辑之前生效）
_RUN_ENTRIES: list[tuple[str, Callable[[Path], dict[str, Any]]]] = [
    ("/api/des/run", lambda tp: dict(_DES_RUN_PAYLOAD)),
    ("/api/des/optimize", lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID}),
    (
        "/api/des/variation",
        lambda tp: {
            "project_id": CASE_ID,
            "scenario_id": SCENARIO_ID,
            "axes": [{"param_name": "safety_stock_multiplier", "values": [1.0]}],
            "replications_per_point": 1,
        },
    ),
    (
        "/api/des/risk-analysis",
        lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID, "n_replications": 2},
    ),
    (
        "/api/des/compare-scenarios",
        lambda tp: {"project_id": CASE_ID, "scenario_ids": [SCENARIO_ID, SECOND_SCENARIO_ID]},
    ),
    ("/api/sop/plan", lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID}),
    ("/api/sop/diagnose-iis", lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID}),
    ("/api/sop/calibrate", lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID}),
    ("/api/sop/reconcile-alx-no", lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID}),
    ("/api/sop/export-erp-review", lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID}),
    ("/api/sop/plan-vs-actual", lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID}),
    ("/api/runs/monte-carlo", lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID}),
    ("/api/routing/gfa", lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID}),
    (
        "/api/studio/calibrate",
        lambda tp: {"project_id": CASE_ID, "scenario_id": SCENARIO_ID, "actuals_dir": str(tp)},
    ),
]


@pytest.fixture()
def gate_env(tmp_path: Path) -> Iterator[tuple[TestClient, Path, Path]]:
    """沙箱案例副本 + 独立工程库 + TestClient（不触发任何自动 bootstrap）。"""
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
        yield client, db_path, tmp_path


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------
def _confirm(client: TestClient, scenario_id: str = SCENARIO_ID):
    return client.post(f"/api/projects/{CASE_ID}/scenarios/{scenario_id}/confirm")


def _gate(client: TestClient, scenario_id: str = SCENARIO_ID):
    return client.get(f"/api/projects/{CASE_ID}/scenarios/{scenario_id}/run-gate")


def _scenario_row(session: Session) -> ScenarioRow:
    scen = session.scalar(
        select(ScenarioRow).where(
            ScenarioRow.project_id == CASE_ID,
            ScenarioRow.scenario_id == SCENARIO_ID,
        )
    )
    assert scen is not None
    return scen


def _inject_site_error(db_path: Path) -> None:
    """绕过保存门禁直接写库，制造一条规范字段模型 ERROR（模拟历史脏数据）。"""
    engine = init_project_db(db_path)
    try:
        with Session(engine) as session:
            scen = _scenario_row(session)
            site = session.scalars(
                select(SiteRow).where(SiteRow.scenario_pk == scen.id).order_by(SiteRow.id)
            ).first()
            assert site is not None
            site.latitude = 95.0
            session.commit()
    finally:
        engine.dispose()


def _inject_csv_pending(db_path: Path) -> None:
    engine = init_project_db(db_path)
    try:
        with Session(engine) as session:
            scen = _scenario_row(session)
            session.add(
                ScenarioCsvSyncStateRow(
                    scenario_pk=scen.id,
                    table_name="sites",
                    error_text="模拟回写失败",
                )
            )
            session.commit()
    finally:
        engine.dispose()


def _rename_first_site(db_path: Path) -> None:
    bundle = load_bundle_from_db(db_path, CASE_ID, SCENARIO_ID)
    rows = bundle.sites.to_dict("records")
    rows[0]["site_name"] = f"{rows[0]['site_name']}_P33"
    res = update_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "sites", rows, write_back_csv=False)
    assert res["saved"] is True, res["errors"]


def _table_ddl_and_counts(db_path: Path) -> tuple[dict[str, Any], dict[str, int]]:
    with closing(sqlite3.connect(db_path)) as conn:
        ddl = {name: sql for name, sql in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")}
        counts = {
            name: int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]) for name in ddl
        }
    return ddl, counts


# ---------------------------------------------------------------------------
# Q8-A 存储：三向验证
# ---------------------------------------------------------------------------
def test_q8a_new_table_three_way_verification(tmp_path: Path) -> None:
    """只增新表：旧库升级后既有表 DDL/数据不变；回滚（删新表）不破坏既有读写；重建库同样具备新表。"""
    case_copy = tmp_path / CASE_ID
    shutil.copytree(CASES_DIR / "examples" / CASE_ID, case_copy)
    db_path = tmp_path / "old_project.sqlite"
    sync_case_to_db(case_copy, db_path)

    # 旧库基线：移除新表（模拟升级前）
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP TABLE IF EXISTS scenario_confirmations")
        conn.commit()
    before_ddl, before_counts = _table_ddl_and_counts(db_path)
    assert "scenario_confirmations" not in before_ddl

    # ① 升级：只补新表
    engine = init_project_db(db_path)
    engine.dispose()
    after_ddl, after_counts = _table_ddl_and_counts(db_path)
    assert "scenario_confirmations" in after_ddl
    for name, sql in before_ddl.items():
        assert after_ddl[name] == sql, f"既有表 {name} 的 DDL 被改动"
        assert after_counts[name] == before_counts[name], f"既有表 {name} 的数据被改动"
    with closing(sqlite3.connect(db_path)) as conn:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(scenario_confirmations)")]
    assert cols == [
        "id",
        "scenario_pk",
        "project_id",
        "scenario_id",
        "data_hash",
        "validation_summary_json",
        "confirmed_at",
    ]
    record = save_scenario_confirmation(
        db_path,
        CASE_ID,
        SCENARIO_ID,
        data_hash="0" * 64,
        validation_summary={"hash_version": "p33-input-v1"},
    )
    assert record["data_hash"] == "0" * 64
    assert get_scenario_confirmation(db_path, CASE_ID, SCENARIO_ID)["data_hash"] == "0" * 64

    # ② 回滚：删除新表后既有读写链路不受影响；再次升级幂等
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP TABLE scenario_confirmations")
        conn.commit()
    bundle = load_bundle_from_db(db_path, CASE_ID, SCENARIO_ID)
    assert not bundle.sites.empty
    res = update_scenario_table_in_db(
        db_path, CASE_ID, SCENARIO_ID, "sites", bundle.sites.to_dict("records"), write_back_csv=False
    )
    assert res["saved"] is True, res["errors"]
    engine = init_project_db(db_path)
    engine.dispose()
    assert get_scenario_confirmation(db_path, CASE_ID, SCENARIO_ID) is None
    assert evaluate_run_gate(db_path, CASE_ID, SCENARIO_ID).reason_code == "NOT_CONFIRMED"

    # ③ 重建：全新库同样具备新表
    rebuilt = tmp_path / "rebuilt.sqlite"
    sync_case_to_db(case_copy, rebuilt)
    rebuilt_ddl, _ = _table_ddl_and_counts(rebuilt)
    assert "scenario_confirmations" in rebuilt_ddl


def test_delete_project_removes_confirmations(gate_env: tuple[TestClient, Path, Path]) -> None:
    client, db_path, _ = gate_env
    assert _confirm(client).status_code == 200
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM scenario_confirmations").fetchone()[0] == 1
    assert client.delete(f"/api/projects/{CASE_ID}").status_code == 200
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM scenario_confirmations").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# 运行入口硬阻断
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path,payload", _RUN_ENTRIES, ids=[entry[0] for entry in _RUN_ENTRIES])
def test_unconfirmed_blocks_every_run_entry(
    gate_env: tuple[TestClient, Path, Path],
    path: str,
    payload: Callable[[Path], dict[str, Any]],
) -> None:
    """未确认输入版本时，全部求解 / 仿真 / 标定入口一律 409，且不带任何绕过参数。"""
    client, _, tmp_path = gate_env
    resp = client.post(path, json=payload(tmp_path))
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert detail["passed"] is False
    assert detail["reason_code"] == "NOT_CONFIRMED"
    assert detail["confirmed_data_hash"] is None
    assert "issues" in detail["report"] and "counts" in detail["report"]


def test_no_bypass_parameters(gate_env: tuple[TestClient, Path, Path]) -> None:
    """请求体或查询串里的 skip_gate / force 等参数一律无效。"""
    client, db_path, _ = gate_env
    payload = dict(_DES_RUN_PAYLOAD)
    payload.update(
        {
            "skip_gate": True,
            "force": True,
            "bypass_gate": True,
            "allow_unconfirmed": True,
            "ignore_errors": True,
        }
    )
    resp = client.post("/api/des/run", json=payload)
    assert resp.status_code == 409
    assert resp.json()["detail"]["reason_code"] == "NOT_CONFIRMED"

    # 确认接口同样不接受绕过参数：存在 ERROR 时仍拒绝确认
    _inject_site_error(db_path)
    resp_confirm = client.post(
        f"/api/projects/{CASE_ID}/scenarios/{SCENARIO_ID}/confirm?skip_gate=true&force=true",
        json={"skip_gate": True, "force": True},
    )
    assert resp_confirm.status_code == 422
    assert resp_confirm.json()["detail"]["reason_code"] == "VALIDATION_ERROR"
    resp_run = client.post("/api/des/run", json=payload)
    assert resp_run.status_code == 422


def test_confirm_then_run_and_data_changed(gate_env: tuple[TestClient, Path, Path]) -> None:
    client, db_path, _ = gate_env
    r = _confirm(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["passed"] is True and body["reason_code"] == "OK"
    assert body["confirmed_data_hash"] == body["data_hash"]
    assert body["confirmed_at"]

    # 幂等：重复确认仍只有一行
    assert _confirm(client).status_code == 200
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM scenario_confirmations").fetchone()[0] == 1

    r_run = client.post("/api/des/run", json=dict(_DES_RUN_PAYLOAD))
    assert r_run.status_code == 200, r_run.text

    # 确认之后数据被修改 → 409 DATA_CHANGED；重新确认后恢复放行
    _rename_first_site(db_path)
    r_changed = client.post("/api/des/run", json=dict(_DES_RUN_PAYLOAD))
    assert r_changed.status_code == 409
    assert r_changed.json()["detail"]["reason_code"] == "DATA_CHANGED"
    assert _confirm(client).status_code == 200
    assert _gate(client).json()["passed"] is True


def test_error_blocks_confirm_and_run_with_cell_level_report(
    gate_env: tuple[TestClient, Path, Path],
) -> None:
    client, db_path, _ = gate_env
    assert _confirm(client).status_code == 200
    _inject_site_error(db_path)

    r_confirm = _confirm(client)
    assert r_confirm.status_code == 422
    detail = r_confirm.json()["detail"]
    assert detail["reason_code"] == "VALIDATION_ERROR"
    assert detail["error_count"] >= 1
    issues = [item for item in detail["report"]["issues"] if item["severity"] == "ERROR"]
    assert any(
        item["table"] == "sites"
        and item["field"] == "latitude"
        and item["code"] == "E_RANGE"
        and isinstance(item["row_index"], int)
        for item in issues
    ), issues

    r_run = client.post("/api/des/run", json=dict(_DES_RUN_PAYLOAD))
    assert r_run.status_code == 422
    assert r_run.json()["detail"]["reason_code"] == "VALIDATION_ERROR"
    assert _gate(client).json()["passed"] is False


def test_csv_sync_pending_blocks_confirm_and_run(gate_env: tuple[TestClient, Path, Path]) -> None:
    client, db_path, _ = gate_env
    _inject_csv_pending(db_path)

    r_confirm = _confirm(client)
    assert r_confirm.status_code == 409
    detail = r_confirm.json()["detail"]
    assert detail["reason_code"] == "CSV_SYNC_PENDING"
    assert detail["csv_sync_pending_tables"] == ["sites"]

    r_run = client.post("/api/sop/plan", json={"project_id": CASE_ID, "scenario_id": SCENARIO_ID})
    assert r_run.status_code == 409
    assert r_run.json()["detail"]["reason_code"] == "CSV_SYNC_PENDING"


# ---------------------------------------------------------------------------
# 哈希口径与状态接口
# ---------------------------------------------------------------------------
def test_hash_is_order_insensitive_and_covers_all_inputs(
    gate_env: tuple[TestClient, Path, Path],
) -> None:
    _, db_path, _ = gate_env
    h0 = compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)
    assert h0 == compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)

    # 行序无关：整表行序反转后哈希不变
    bundle = load_bundle_from_db(db_path, CASE_ID, SCENARIO_ID)
    reversed_rows = list(reversed(bundle.sites.to_dict("records")))
    res = update_scenario_table_in_db(db_path, CASE_ID, SCENARIO_ID, "sites", reversed_rows, write_back_csv=False)
    assert res["saved"] is True, res["errors"]
    assert compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID) == h0

    # 主数据变更 → 哈希变化
    _rename_first_site(db_path)
    h1 = compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)
    assert h1 != h0

    # 产线班次阶梯（Q8-A）变更 → 哈希变化
    bundle = load_bundle_from_db(db_path, CASE_ID, SCENARIO_ID)
    line_id = str(bundle.production_lines["line_id"].iloc[0])
    res_tiers = update_production_shift_tiers_in_db(
        db_path,
        CASE_ID,
        SCENARIO_ID,
        [{"line_id": line_id, "period_id": "2027-01", "base_shifts": 2, "max_shifts": 3}],
    )
    assert res_tiers["saved"] is True, res_tiers["errors"]
    h2 = compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)
    assert h2 != h1

    # 库存策略配置（Q8-A）变更 → 哈希变化
    engine = init_project_db(db_path)
    try:
        with Session(engine) as session:
            scen = _scenario_row(session)
            row = session.scalar(
                select(InventoryPolicyExtensionRow).where(
                    InventoryPolicyExtensionRow.scenario_pk == scen.id
                )
            )
            if row is None:
                session.add(
                    InventoryPolicyExtensionRow(
                        scenario_pk=scen.id,
                        facility_id="__P33_HASH__",
                        sku_id="__P33_HASH__",
                    )
                )
            else:
                row.safety_stock = float(row.safety_stock or 0.0) + 1.0
            session.commit()
    finally:
        engine.dispose()
    h3 = compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)
    assert h3 != h2

    # 情景参数变更 → 哈希变化
    engine = init_project_db(db_path)
    try:
        with Session(engine) as session:
            _scenario_row(session).period_demand_multipliers_json = '{"2026-01": 1.1}'
            session.commit()
    finally:
        engine.dispose()
    assert compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID) != h3


def test_run_gate_status_endpoint_and_unknown_scenario(
    gate_env: tuple[TestClient, Path, Path],
) -> None:
    client, db_path, _ = gate_env
    r = _gate(client)
    assert r.status_code == 200
    body = r.json()
    assert body["passed"] is False and body["reason_code"] == "NOT_CONFIRMED"
    assert body["status_code"] == 409
    assert body["error_count"] == 0
    assert body["data_hash"] == compute_input_data_hash(db_path, CASE_ID, SCENARIO_ID)

    decision = confirm_scenario_inputs(db_path, CASE_ID, SCENARIO_ID)
    assert decision.passed is True
    assert _gate(client).json()["passed"] is True
    assert _gate(client).json()["confirmed_data_hash"] == decision.data_hash

    assert _gate(client, "NO_SUCH_SCENARIO").status_code == 404
    assert _confirm(client, "NO_SUCH_SCENARIO").status_code == 404
    r_run = client.post(
        "/api/des/run",
        json={**_DES_RUN_PAYLOAD, "scenario_id": "NO_SUCH_SCENARIO"},
    )
    assert r_run.status_code == 404
