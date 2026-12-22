"""C1 旧库三向验证（升级 / 删表降级 / 重建）——基于**真实旧库副本**。

用法（在仓库根目录、已设置 ``PYTHONPATH=C:\\AI\\Anylo``）::

    python docs/evidence/p3c/verify_old_db_three_way.py <旧库 project.sqlite> <cases 目录>

三向含义（本轮零破坏方案 Q8-A）：

1. **升级**：旧库（无 ``production_shift_tiers``）在首次访问时按需建表；既有 16 张表的
   建表 SQL、列集合与行数必须**逐字节/逐列不变**（证明零 DDL 落在既有表上）。
2. **删表降级**：手工 ``DROP TABLE production_shift_tiers`` 后，既有 16 张表的读写仍然可用；
   系统在下次访问时按需重建该表（自愈）。
3. **重建**：重建后可正常读写（默认值回填、整表替换、校验阻断）。

所有断言失败即抛错；脚本只操作**副本**，不修改传入的旧库与案例目录。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from engine import schema_registry as registry
from engine.storage.repository import VALID_SCENARIO_TABLES
from web.api.config import AppConfig
from web.api.main import create_app

TABLE = "production_shift_tiers"
EXPECTED_NEW_COLUMNS = ["id", "scenario_pk"] + [
    f["name"] for f in registry.describe_table(TABLE)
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
            for name, sql in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table'"
            )
        }
        columns = {
            name: [row[1] for row in conn.execute(f"PRAGMA table_info({name})")]
            for name in tables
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


def main() -> int:
    src_db = Path(sys.argv[1]).resolve()
    cases_dir = Path(sys.argv[2]).resolve()
    assert src_db.exists(), f"旧库不存在: {src_db}"

    workdir = Path(tempfile.mkdtemp(prefix="p3c_three_way_"))
    db_path = workdir / "project.sqlite"
    shutil.copy2(src_db, db_path)
    say(f"旧库副本: {db_path}")
    say(f"旧库来源: {src_db}")

    before = snapshot(db_path)
    assert TABLE not in before["tables"], "旧库不应已含新表（否则不是旧库）"
    say(f"升级前：共 {len(before['tables'])} 张表，{TABLE} 不存在")

    cfg = AppConfig(
        root_dir=workdir,
        project_db=db_path,
        cases_dir=cases_dir,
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
        say("\n[1/3] 升级：旧库首次访问按需建表")
        resp = client.get(f"{base}/tables-summary")
        assert resp.status_code == 200, resp.text
        entry = next(i for i in resp.json()["tables"] if i["table_name"] == TABLE)
        say(f"  汇总条目：{json.dumps(entry, ensure_ascii=False)}")
        assert entry["db_editable"] is True and entry["in_registry"] is True
        assert entry["csv_file"] is None and entry["row_count"] == 0

        after_upgrade = snapshot(db_path)
        assert TABLE in after_upgrade["tables"], "新表未按需创建"
        assert after_upgrade["columns"][TABLE] == EXPECTED_NEW_COLUMNS, (
            f"新表列与规范字段模型不一致: {after_upgrade['columns'][TABLE]}"
        )
        say(f"  ✓ 新表已创建，列 = {EXPECTED_NEW_COLUMNS}")
        assert_legacy_unchanged(before, after_upgrade, "升级")

        # 新表写入一条只填主键的行 → 默认值回填
        line_ids = client.get(f"{base}/tables/production_lines", params={"limit": 5}).json()["rows"]
        line_id = line_ids[0]["line_id"]
        put = client.put(
            f"{base}/tables/{TABLE}",
            json={
                "rows": [{"line_id": line_id, "period_id": ""}],
                "dry_run": False,
                "write_back_csv": False,
            },
        )
        assert put.status_code == 200, put.text
        assert put.json()["saved"] is True
        after_put = snapshot(db_path)
        assert after_put["counts"][TABLE] == 1
        assert_legacy_unchanged(before, after_put, "升级后写入")
        preview = client.get(f"{base}/tables/{TABLE}", params={"limit": 50}).json()
        row = preview["rows"][0]
        say(
            "  ✓ 默认值回填落盘："
            + json.dumps(
                {
                    k: row[k]
                    for k in (
                        "line_id",
                        "period_id",
                        "base_shifts",
                        "max_shifts",
                        "hours_per_shift_month",
                        "calibrated_effective_cap_ratio",
                        "subcontract_allowed",
                    )
                },
                ensure_ascii=False,
            )
        )
        assert row["period_id"] == "DEFAULT"
        assert row["base_shifts"] == 2 and row["max_shifts"] == 3
        assert row["subcontract_allowed"] is True

        # ---------------- 2. 删表降级 ----------------
        say("\n[2/3] 删表降级：DROP 新表后既有功能仍可用")
        with sqlite3.connect(db_path) as conn:
            conn.execute(f"DROP TABLE {TABLE}")
            conn.commit()
        dropped = snapshot(db_path)
        assert TABLE not in dropped["tables"]
        assert_legacy_unchanged(before, dropped, "删表后")

        resp = client.get(f"{base}/tables/production_lines", params={"limit": 5})
        assert resp.status_code == 200, resp.text
        assert len(resp.json()["rows"]) > 0
        say("  ✓ 既有表预览仍 200 且有数据（缺表不阻塞既有功能）")
        healed = snapshot(db_path)
        assert TABLE in healed["tables"], "访问后未按需重建"
        say("  ✓ 系统在下一次访问时按需重建新表（自愈）；删表会丢失该表数据，回滚需先备份")
        assert_legacy_unchanged(before, healed, "重建后")

        # ---------------- 3. 重建后读写 ----------------
        say("\n[3/3] 重建：重建后可正常读写与校验阻断")
        empty = client.get(f"{base}/tables/{TABLE}", params={"limit": 50}).json()
        assert empty["total_rows"] == 0, "删表后数据应为空（未备份即丢失）"
        ok = client.put(
            f"{base}/tables/{TABLE}",
            json={
                "rows": [
                    {"line_id": line_id, "period_id": "2027-02", "season_code": "PEAK"},
                    {"line_id": line_id, "period_id": ""},
                ],
                "dry_run": False,
                "write_back_csv": False,
            },
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["row_count"] == 2
        say("  ✓ 重建后写入 2 行成功（整表替换语义）")

        blocked = client.put(
            f"{base}/tables/{TABLE}",
            json={
                "rows": [{"line_id": line_id, "period_id": "", "base_shifts": 3, "max_shifts": 1}],
                "dry_run": False,
                "write_back_csv": False,
            },
        )
        assert blocked.status_code == 422, blocked.text
        codes = {i["code"] for i in blocked.json()["detail"]["report"]["issues"]}
        assert "E_CROSS_FIELD" in codes, codes
        still = client.get(f"{base}/tables/{TABLE}", params={"limit": 50}).json()
        assert still["total_rows"] == 2, "错误态保存必须被阻断且不写库"
        say(f"  ✓ 跨字段错误阻断（{sorted(codes)}）且库内仍为 2 行")

        final = snapshot(db_path)
        assert_legacy_unchanged(before, final, "全程结束")

    say("\n结论：升级 / 删表降级 / 重建 三向均通过；既有 16 张表全程零 DDL、零行数变化。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
