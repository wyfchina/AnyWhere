"""C2 旧库三向验证（升级 / 删表降级 / 重建）——基于**真实旧库副本**。

用法（在仓库根目录、已设置 ``PYTHONPATH=C:\\AI\\Anylo``）::

    python docs/evidence/p3c2/verify_old_db_three_way.py <旧库 project.sqlite> <cases 目录>

三向含义（本轮零破坏方案）：

1. **升级**：旧库（无 ``scenario_csv_sync_states``）在首次访问时按需建表；既有 16 张表的
   建表 SQL、列集合与行数必须不变（证明零 DDL 落在既有表上）；随后注入 CSV 写盘失败，
   验证「待同步」状态落库、汇总如实返回、跨应用实例不丢失。
2. **删表降级**：手工 ``DROP TABLE scenario_csv_sync_states`` 后，既有 16 张表读写仍可用；
   系统在下次访问时按需重建该表（自愈）；**删表会丢失状态行**（回滚需先备份）。
3. **重建**：重建后状态可再次写入；库内重试回写成功后状态清除；无差异返回 409、
   Q8-A 独立表返回 400。

脚本只操作**副本**：旧库复制到临时目录；逐工程把案例目录复制到临时目录，并把副本库中的
``case_dir`` 改指向副本，结束时校验传入案例目录的逐文件哈希未变（不写传入的旧库与案例目录）。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from engine.storage.repository import VALID_SCENARIO_TABLES
from web.api.config import AppConfig
from web.api.main import create_app

TABLE = "scenario_csv_sync_states"
EXPECTED_NEW_COLUMNS = [
    "id",
    "scenario_pk",
    "table_name",
    "error_text",
    "attempt_count",
    "first_failed_at",
    "last_attempt_at",
]

log_lines: list[str] = []


def say(msg: str) -> None:
    print(msg, flush=True)
    log_lines.append(msg)


def snapshot(db_path: Path) -> dict[str, Any]:
    """记录全部表的建表 SQL、列集合与行数（用于证明既有表零变化）。"""
    with sqlite3.connect(db_path) as conn:
        tables = {
            name: sql
            for name, sql in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")
        }
        columns = {
            name: [row[1] for row in conn.execute(f"PRAGMA table_info({name})")] for name in tables
        }
        counts: dict[str, int | None] = {}
        for name in tables:
            try:
                counts[name] = int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
            except sqlite3.Error:
                counts[name] = None
    return {"tables": tables, "columns": columns, "counts": counts}


def assert_legacy_unchanged(before: dict[str, Any], now: dict[str, Any], stage: str) -> None:
    for name in VALID_SCENARIO_TABLES:
        assert name in before["tables"], f"旧库缺少既有表 {name}"
        assert now["tables"].get(name) == before["tables"][name], f"[{stage}] {name} 建表 SQL 变化"
        assert now["columns"].get(name) == before["columns"][name], f"[{stage}] {name} 列集合变化"
        assert now["counts"].get(name) == before["counts"][name], f"[{stage}] {name} 行数变化"
    say(f"  ✓ [{stage}] 既有 16 张表：建表 SQL / 列集合 / 行数全部不变")


def _boom_replace(src, dst) -> None:  # noqa: ANN001 - 注入原子替换失败
    raise OSError("injected replace failure")


def _dir_digest(path: Path) -> dict[str, str]:
    """目录下全部文件的 sha256（用于证明脚本没有写入传入的案例目录）。"""
    import hashlib

    out: dict[str, str] = {}
    for item in sorted(path.rglob("*")):
        if item.is_file():
            out[item.relative_to(path).as_posix()] = hashlib.sha256(item.read_bytes()).hexdigest()
    return out


def _resolve_case_dir(project_id: str, case_dir: str, src_cases: Path) -> Path:
    """定位案例目录：优先库内 ``case_dir``，其次按工程名在传入目录中查找。"""
    candidates: list[Path] = []
    if case_dir:
        candidates.append(Path(case_dir))
    candidates.extend(
        [
            src_cases / project_id,
            src_cases / "examples" / project_id,
            src_cases / "cases" / project_id,
        ]
    )
    for cand in candidates:
        if cand.is_dir() and (cand / "base").is_dir():
            return cand
    raise SystemExit(f"未找到案例目录: project={project_id} case_dir={case_dir} src_cases={src_cases}")


def _summary_entry(client: TestClient, base: str, table_name: str) -> dict[str, Any]:
    resp = client.get(f"{base}/tables-summary")
    assert resp.status_code == 200, resp.text
    return next(i for i in resp.json()["tables"] if i["table_name"] == table_name)


def main() -> int:
    src_db = Path(sys.argv[1]).resolve()
    src_cases = Path(sys.argv[2]).resolve()
    assert src_db.exists(), f"旧库不存在: {src_db}"
    assert src_cases.is_dir(), f"案例目录不存在: {src_cases}"

    workdir = Path(tempfile.mkdtemp(prefix="p3c2_three_way_"))
    db_path = workdir / "project.sqlite"
    shutil.copy2(src_db, db_path)
    cases_copy = workdir / "cases"
    cases_copy.mkdir(parents=True, exist_ok=True)
    say(f"旧库副本: {db_path}")
    say(f"旧库来源: {src_db}")

    # 逐工程复制案例目录，并把副本库中的 case_dir 改指向副本（脚本只写副本，不写传入目录）
    src_case_dirs: dict[str, Path] = {}
    src_digests: dict[str, dict[str, str]] = {}
    with sqlite3.connect(db_path) as conn:
        project_rows = conn.execute("SELECT project_id, case_dir FROM projects").fetchall()
        for project_id, case_dir in project_rows:
            src_case = _resolve_case_dir(str(project_id), str(case_dir or ""), src_cases)
            dst_case = cases_copy / src_case.name
            if not dst_case.is_dir():
                shutil.copytree(src_case, dst_case)
            conn.execute(
                "UPDATE projects SET case_dir = ? WHERE project_id = ?",
                (str(dst_case), project_id),
            )
            src_case_dirs[str(project_id)] = src_case
            src_digests[str(project_id)] = _dir_digest(src_case)
            say(f"案例副本: {dst_case}（来源 {src_case}，库内 case_dir 已改指向副本）")
        conn.commit()

    before = snapshot(db_path)
    assert TABLE not in before["tables"], "旧库不应已含新表（否则不是旧库）"
    say(f"升级前：共 {len(before['tables'])} 张表，{TABLE} 不存在")

    cfg = AppConfig(
        root_dir=workdir,
        project_db=db_path,
        cases_dir=cases_copy,
        runs_dir=workdir / "runs",
        exports_dir=workdir / "exports",
        ui_dist_dir=workdir / "ui_dist_missing",
        auto_bootstrap=False,
    )

    with TestClient(create_app(cfg)) as client:
        projects = client.get("/api/projects").json()["projects"]
        project_id = projects[0]["project_id"]
        scenarios = client.get(f"/api/projects/{project_id}/scenarios").json()["scenarios"]
        scenario_id = scenarios[0]["scenario_id"]
        base = f"/api/projects/{project_id}/scenarios/{scenario_id}"
        say(f"被测工程 / 情景：{project_id} / {scenario_id}")

        # ---------------- 1. 升级 ----------------
        say("\n[1/3] 升级：旧库首次访问按需建表 + 失败状态落库")
        entry = _summary_entry(client, base, "demand_orders")
        say(f"  汇总条目（干净态）：{json.dumps(entry, ensure_ascii=False)}")
        assert entry["csv_sync_pending"] is False
        assert entry["csv_sync_error"] is None
        assert entry["csv_sync_attempts"] == 0

        after_upgrade = snapshot(db_path)
        assert TABLE in after_upgrade["tables"], "新表未按需创建"
        assert after_upgrade["columns"][TABLE] == EXPECTED_NEW_COLUMNS, (
            f"新表列与预期不一致: {after_upgrade['columns'][TABLE]}"
        )
        say(f"  ✓ 新表已创建，列 = {EXPECTED_NEW_COLUMNS}")
        assert_legacy_unchanged(before, after_upgrade, "升级")

        # 注入写盘失败 → 状态落库
        url = f"{base}/tables/demand_orders"
        rows = client.get(f"{url}?limit=5000").json()["rows"]
        rows[0]["order_qty"] = float(rows[0]["order_qty"]) + 1.0
        original_replace = os.replace
        os.replace = _boom_replace  # type: ignore[assignment]
        try:
            saved = client.put(url, json={"rows": rows, "dry_run": False, "write_back_csv": True})
        finally:
            os.replace = original_replace  # type: ignore[assignment]
        assert saved.status_code == 200, saved.text
        assert saved.json()["csv_sync_pending"] is True
        entry = _summary_entry(client, base, "demand_orders")
        say(f"  汇总条目（失败后）：{json.dumps(entry, ensure_ascii=False)}")
        assert entry["csv_sync_pending"] is True
        assert entry["csv_sync_attempts"] == 1
        assert entry["csv_sync_error"] and "CSV 待同步" in entry["csv_sync_error"]
        assert entry["csv_sync_last_attempt_at"]
        say("  ✓ 写盘失败后状态落库：pending=true、次数=1、含失败原因与最近尝试时间")
        assert_legacy_unchanged(before, snapshot(db_path), "失败状态落库")

        # 跨应用实例（模拟重启 / 交接）
        with TestClient(create_app(cfg)) as fresh:
            fresh_entry = _summary_entry(fresh, base, "demand_orders")
            assert fresh_entry["csv_sync_pending"] is True
            assert fresh_entry["csv_sync_attempts"] == 1
        say("  ✓ 新建应用实例（模拟重启/交接）仍能看到待同步状态")

        # ---------------- 2. 删表降级 ----------------
        say("\n[2/3] 删表降级：DROP 新表后既有功能仍可用")
        with sqlite3.connect(db_path) as conn:
            conn.execute(f"DROP TABLE {TABLE}")
            conn.commit()
        dropped = snapshot(db_path)
        assert TABLE not in dropped["tables"]
        assert_legacy_unchanged(before, dropped, "删表后")

        resp = client.get(f"{base}/tables/production_lines?limit=5")
        assert resp.status_code == 200, resp.text
        assert len(resp.json()["rows"]) > 0
        say("  ✓ 既有表预览仍 200 且有数据（缺表不阻塞既有功能）")
        healed = snapshot(db_path)
        assert TABLE in healed["tables"], "访问后未按需重建"
        say("  ✓ 系统在下一次访问时按需重建新表（自愈）；删表会丢失状态行，回滚需先备份")
        assert_legacy_unchanged(before, healed, "重建后")
        after_drop_entry = _summary_entry(client, base, "demand_orders")
        assert after_drop_entry["csv_sync_pending"] is False, "删表后状态行已丢失，应回到未待同步"
        say("  ✓ 删表后状态行丢失（预期）：汇总回到 pending=false，工程库数据未受影响")

        # ---------------- 3. 重建后读写 ----------------
        say("\n[3/3] 重建：状态可再次写入，库内重试回写成功后清除")
        rows2 = client.get(f"{url}?limit=5000").json()["rows"]
        rows2[0]["order_qty"] = float(rows2[0]["order_qty"]) + 1.0
        os.replace = _boom_replace  # type: ignore[assignment]
        try:
            saved2 = client.put(url, json={"rows": rows2, "dry_run": False, "write_back_csv": True})
            resync_fail = client.post(f"{url}/csv-resync")
        finally:
            os.replace = original_replace  # type: ignore[assignment]
        assert saved2.status_code == 200 and saved2.json()["csv_sync_pending"] is True
        assert resync_fail.status_code == 200, resync_fail.text
        assert resync_fail.json()["csv_sync_pending"] is True
        entry = _summary_entry(client, base, "demand_orders")
        assert entry["csv_sync_attempts"] == 2, entry
        say(f"  ✓ 重建后再次失败：次数递增到 {entry['csv_sync_attempts']}，错误文本已更新")

        resync_ok = client.post(f"{url}/csv-resync")
        assert resync_ok.status_code == 200, resync_ok.text
        body = resync_ok.json()
        assert body["saved"] is False and body["written_csv_path"]
        assert body["csv_sync_pending"] is False and body["locally_edited"] is False
        entry = _summary_entry(client, base, "demand_orders")
        assert entry["csv_sync_pending"] is False
        assert entry["csv_sync_attempts"] == 0
        assert entry["csv_sync_error"] is None
        say("  ✓ 库内重试回写成功：状态清除、标记清除、汇总回到 pending=false")

        no_divergence = client.post(f"{base}/tables/products/csv-resync")
        assert no_divergence.status_code == 409, no_divergence.text
        say(f"  ✓ 无待同步差异返回 409：{no_divergence.json()['detail']}")
        q8a = client.post(f"{base}/tables/production_shift_tiers/csv-resync")
        assert q8a.status_code == 400, q8a.text
        say(f"  ✓ Q8-A 独立表返回 400：{q8a.json()['detail']}")

        final = snapshot(db_path)
        assert_legacy_unchanged(before, final, "全程结束")

    for project_id, src_case in src_case_dirs.items():
        assert _dir_digest(src_case) == src_digests[project_id], f"脚本写入了传入的案例目录: {src_case}"
    say("  ✓ 传入的案例目录逐文件哈希未变（脚本只写副本）")

    say("\n结论：升级 / 删表降级 / 重建 三向均通过；既有 16 张表全程零 DDL、零行数变化。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
