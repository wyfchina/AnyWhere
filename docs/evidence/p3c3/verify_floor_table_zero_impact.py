"""C3-2b 保底表零破坏验证——基于**真实旧库副本**（由基线提交 e1bf9fa 的 engine 构建）。

用法（在仓库根目录、已设置 ``PYTHONPATH=C:\\AI\\Anylo``）::

    python docs/evidence/p3c3/verify_floor_table_zero_impact.py <旧库 project.sqlite> <案例目录>

验证目标（③ 显式最低库存保底只新增一张表、绝不改动既有数据）：

1. **升级**：旧库（无 ``inventory_policy_floors``）首次访问按需建表；保底表**为空**（系统绝不隐式
   生成、不做迁移回填）；既有表（16 张业务表 + C3-1 的 4 张策略配置表）建表 SQL / 列集合 / 行数
   全部不变；``inventory_policies`` 逐行内容摘要不变；迁移幂等。
2. **契约**：``tables-summary`` 不含保底表与 4 张配置表；``registry.has_table`` 对保底表为 False
   （不进入规范字段模型，对象树契约不变）。
3. **录入与交接**：用户显式录入一行保底后，读取接口与新建应用实例（模拟重启/交接）均可见；
   （情景, 站点, 产品）唯一约束拒绝重复行。
4. **删表降级**：DROP 保底表后既有表读写仍可用；下次访问按需重建**空表**（自愈）；
   删表会丢失保底配置行（回滚需先备份）。

脚本只操作**副本**：旧库复制到临时目录、案例目录复制到临时目录并把副本库中的 ``case_dir`` 改指向
副本；结束时校验传入案例目录的逐文件哈希未变（不写传入的旧库与案例目录）。
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from engine import schema_registry as registry
from engine.storage.models import InventoryPolicyFloorRow, ScenarioRow
from engine.storage.repository import (
    VALID_SCENARIO_TABLES,
    init_project_db,
    load_inventory_policy_config,
    load_inventory_policy_extensions,
    load_inventory_policy_floors,
    migrate_inventory_policy_extensions,
)
from web.api.config import AppConfig
from web.api.main import create_app

FLOOR_TABLE = "inventory_policy_floors"
C31_CONFIG_TABLES: tuple[str, ...] = (
    "inventory_policy_templates",
    "inventory_policy_assignments",
    "inventory_policy_extensions",
    "run_policy_snapshots",
)
EXPECTED_FLOOR_COLUMNS = [
    "id",
    "scenario_pk",
    "facility_id",
    "sku_id",
    "min_stock_floor",
    "source",
    "notes",
    "created_at",
    "updated_at",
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


def assert_pre_existing_unchanged(
    before: dict[str, Any], now: dict[str, Any], stage: str
) -> None:
    for name in sorted(before["tables"]):
        assert name != FLOOR_TABLE
        assert now["tables"].get(name) == before["tables"][name], f"[{stage}] {name} 建表 SQL 变化"
        assert now["columns"].get(name) == before["columns"][name], f"[{stage}] {name} 列集合变化"
        assert now["counts"].get(name) == before["counts"][name], f"[{stage}] {name} 行数变化"
    for name in VALID_SCENARIO_TABLES:
        assert name in before["tables"], f"旧库缺少既有业务表 {name}"
    say(
        f"  ✓ [{stage}] 既有 {len(before['tables'])} 张表（含 16 张业务表）："
        "建表 SQL / 列集合 / 行数全部不变"
    )


def _policy_rows_digest(db_path: Path) -> str:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM inventory_policies ORDER BY id").fetchall()
    return hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()


def _dir_digest(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in sorted(path.rglob("*")):
        if item.is_file():
            out[item.relative_to(path).as_posix()] = hashlib.sha256(item.read_bytes()).hexdigest()
    return out


def _exec(db_path: Path, sql: str) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(sql)
        conn.commit()


def main() -> int:
    src_db = Path(sys.argv[1]).resolve()
    src_case = Path(sys.argv[2]).resolve()
    assert src_db.exists(), f"旧库不存在: {src_db}"
    assert (src_case / "base").is_dir(), f"案例目录不存在: {src_case}"

    workdir = Path(tempfile.mkdtemp(prefix="p3c2b_floor_"))
    db_path = workdir / "project.sqlite"
    shutil.copy2(src_db, db_path)
    cases_copy = workdir / "cases"
    cases_copy.mkdir(parents=True, exist_ok=True)
    case_copy = cases_copy / src_case.name
    shutil.copytree(src_case, case_copy)
    src_case_digest = _dir_digest(src_case)

    say(f"旧库来源: {src_db}")
    say(f"旧库副本: {db_path}")
    say(f"案例副本: {case_copy}（来源 {src_case}）")

    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE projects SET case_dir = ?", (str(case_copy),))
        conn.commit()

    before = snapshot(db_path)
    assert FLOOR_TABLE not in before["tables"], f"旧库不应已含 {FLOOR_TABLE}（否则不是旧库）"
    policy_digest_before = _policy_rows_digest(db_path)
    policy_count = int(before["counts"]["inventory_policies"])
    say(
        f"升级前：共 {len(before['tables'])} 张表，{FLOOR_TABLE} 不存在；"
        f"全库库存策略行 {policy_count}"
    )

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
        say("\n[1/4] 升级：旧库首次访问按需建表，保底表为空（不回填）")
        after = snapshot(db_path)
        assert FLOOR_TABLE in after["tables"], f"保底表未按需创建: {FLOOR_TABLE}"
        assert after["columns"][FLOOR_TABLE] == EXPECTED_FLOOR_COLUMNS, after["columns"][FLOOR_TABLE]
        assert after["counts"][FLOOR_TABLE] == 0, "保底表不应被隐式回填"
        say(f"  ✓ {FLOOR_TABLE} 已按需创建，列与预期一致，且为 0 行（系统绝不隐式生成保底）")
        assert_pre_existing_unchanged(before, after, "升级")
        assert _policy_rows_digest(db_path) == policy_digest_before, "升级改动了 inventory_policies"
        say("  ✓ inventory_policies 逐行内容摘要未变")

        ext = load_inventory_policy_extensions(db_path, project_id, scenario_id)
        assert len(ext) == policy_count, (len(ext), policy_count)
        say(f"  ✓ 既有扩展行未被改动：全库 {policy_count} 行、本情景 {len(ext)} 行")
        again = migrate_inventory_policy_extensions(db_path)
        assert again["created"] == 0, again
        say(f"  ✓ 迁移幂等：再次执行 created=0（扫描情景 {again['scenarios']} 个）")
        assert load_inventory_policy_floors(db_path, project_id, scenario_id) == []
        assert load_inventory_policy_config(db_path, project_id, scenario_id)["floors"] == []
        say("  ✓ 读取接口返回空保底：旧案例行为与 C3-2b 之前完全一致")

        # ---------------- 2. 契约 ----------------
        say("\n[2/4] 契约：保底表不进入规范字段模型与 tables-summary")
        assert not registry.has_table(FLOOR_TABLE)
        for name in C31_CONFIG_TABLES:
            assert not registry.has_table(name)
        summary = client.get(f"{base}/tables-summary")
        assert summary.status_code == 200, summary.text
        names = {item["table_name"] for item in summary.json()["tables"]}
        assert FLOOR_TABLE not in names
        assert set(C31_CONFIG_TABLES).isdisjoint(names)
        say("  ✓ tables-summary 契约不变：不含保底表与 4 张策略配置表")

        # ---------------- 3. 录入与交接 ----------------
        say("\n[3/4] 录入与交接：用户显式录入保底、唯一约束、跨实例可见")
        engine = init_project_db(db_path)
        try:
            with Session(engine) as session:
                spk = int(
                    session.scalar(
                        select(ScenarioRow.id).where(
                            ScenarioRow.project_id == project_id,
                            ScenarioRow.scenario_id == scenario_id,
                        )
                    )
                )
                session.add(
                    InventoryPolicyFloorRow(
                        scenario_pk=spk,
                        facility_id="PLT_01",
                        sku_id="RM_01",
                        min_stock_floor=150.0,
                        source="user_entered",
                    )
                )
                session.commit()
                dup_error = False
                try:
                    session.add(
                        InventoryPolicyFloorRow(
                            scenario_pk=spk,
                            facility_id="PLT_01",
                            sku_id="RM_01",
                            min_stock_floor=99.0,
                        )
                    )
                    session.commit()
                except IntegrityError:
                    dup_error = True
                    session.rollback()
                assert dup_error, "唯一约束未拒绝重复（情景, 站点, 产品）保底行"
        finally:
            engine.dispose()
        say("  ✓ 唯一约束拒绝重复（情景, 站点, 产品）保底行")

        rows = load_inventory_policy_floors(db_path, project_id, scenario_id)
        assert len(rows) == 1 and float(rows[0]["min_stock_floor"]) == 150.0
        assert rows[0]["source"] == "user_entered"
        assert (
            load_inventory_policy_config(db_path, project_id, scenario_id)["floors"][0][
                "min_stock_floor"
            ]
            == 150.0
        )
        say("  ✓ 读取接口与策略配置聚合均返回该行（来源 user_entered）")

        with TestClient(create_app(cfg)) as fresh:
            assert fresh.get(f"{base}/tables/inventory_policies?limit=1").status_code == 200
        assert len(load_inventory_policy_floors(db_path, project_id, scenario_id)) == 1
        say("  ✓ 新建应用实例（模拟重启/交接）后保底行仍在")

        after_write = snapshot(db_path)
        assert_pre_existing_unchanged(before, after_write, "录入后")

        # ---------------- 4. 删表降级 ----------------
        say("\n[4/4] 删表降级：DROP 保底表后既有功能仍可用，下次访问按需重建空表")
        _exec(db_path, f'DROP TABLE "{FLOOR_TABLE}"')
        dropped = snapshot(db_path)
        assert FLOOR_TABLE not in dropped["tables"]
        assert_pre_existing_unchanged(before, dropped, "删表后")

        resp = client.get(f"{base}/tables/inventory_policies?limit=5")
        assert resp.status_code == 200, resp.text
        assert len(resp.json()["rows"]) > 0
        say("  ✓ 既有表预览仍 200 且有数据（缺表不阻塞既有功能）")

        with TestClient(create_app(cfg)) as healed_client:
            assert healed_client.get(f"{base}/tables-summary").status_code == 200
        healed = snapshot(db_path)
        assert FLOOR_TABLE in healed["tables"], "访问后未按需重建保底表"
        assert healed["counts"][FLOOR_TABLE] == 0
        say("  ✓ 下次访问按需重建**空表**（自愈）；删表会丢失保底配置行，回滚需先备份")
        assert_pre_existing_unchanged(before, healed, "重建后")

        final = snapshot(db_path)
        assert_pre_existing_unchanged(before, final, "全程结束")
        assert _policy_rows_digest(db_path) == policy_digest_before

    assert _dir_digest(src_case) == src_case_digest, f"脚本写入了传入的案例目录: {src_case}"
    say("  ✓ 传入的案例目录逐文件哈希未变（脚本只写副本）")

    say("\n结论：保底表升级 / 契约 / 录入交接 / 删表降级 四向均通过；既有表全程零 DDL、零行数变化。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
