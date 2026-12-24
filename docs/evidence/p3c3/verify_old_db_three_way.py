"""C3-1 旧库三向验证（升级 / 删表降级 / 重建）——基于**真实旧库副本**。

用法（在仓库根目录、已设置 ``PYTHONPATH=C:\\AI\\Anylo``）::

    python docs/evidence/p3c3/verify_old_db_three_way.py <旧库 project.sqlite> <cases 目录>

三向含义（本轮零破坏方案）：

1. **升级**：旧库（无 4 张库存策略新表）首次访问按需建表，启动迁移补齐扩展行；
   既有 16 张表建表 SQL / 列集合 / 行数不变，``inventory_policies`` 逐行内容不变；
   迁移幂等；``tables-summary`` 契约不含新表。
2. **删表降级**：DROP 4 张新表后既有表读写仍可用；下次访问按需重建空表（自愈）；
   **删表会丢失策略配置行**（回滚需先备份），重建后需重新执行迁移（重启服务或显式调用）。
3. **重建**：重建 + 迁移后扩展行可再次写入（用户录入），唯一约束拒绝重复行，
   运行快照可写入与读取，跨应用实例（模拟交接）仍可见；既有 16 张表全程不变。

脚本只操作**副本**：旧库复制到临时目录；逐工程把案例目录复制到临时目录，并把副本库中的
``case_dir`` 改指向副本，结束时校验传入案例目录的逐文件哈希未变（不写传入的旧库与案例目录）。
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

from engine import schema_registry as registry
from engine.storage.repository import (
    VALID_SCENARIO_TABLES,
    get_inventory_policy_assignments,
    get_run_policy_snapshot,
    load_inventory_policy_extensions,
    load_inventory_policy_templates,
    migrate_inventory_policy_extensions,
    save_run_policy_snapshot,
)
from web.api.config import AppConfig
from web.api.main import create_app

NEW_TABLES: tuple[str, ...] = (
    "inventory_policy_templates",
    "inventory_policy_assignments",
    "inventory_policy_extensions",
    "run_policy_snapshots",
)

EXPECTED_COLUMNS: dict[str, list[str]] = {
    "inventory_policy_templates": [
        "id",
        "project_id",
        "template_code",
        "version",
        "is_current",
        "template_name",
        "policy_type",
        "review_mode",
        "review_period_days",
        "reorder_point",
        "order_up_to_S",
        "order_qty",
        "dos_target_days",
        "dos_rop_days",
        "safety_stock",
        "safety_stock_method",
        "description",
        "created_at",
    ],
    "inventory_policy_assignments": [
        "id",
        "scenario_pk",
        "scope",
        "facility_id",
        "enabled",
        "policy_type",
        "review_mode",
        "review_period_days",
        "reorder_point",
        "order_up_to_S",
        "order_qty",
        "dos_target_days",
        "dos_rop_days",
        "safety_stock",
        "template_code",
        "template_version",
        "source",
        "notes",
        "created_at",
        "updated_at",
    ],
    "inventory_policy_extensions": [
        "id",
        "scenario_pk",
        "facility_id",
        "sku_id",
        "policy_type",
        "policy_source",
        "review_mode",
        "review_period_days",
        "reorder_point",
        "reorder_point_source",
        "safety_stock",
        "safety_stock_source",
        "order_qty",
        "order_qty_source",
        "template_code",
        "template_version",
        "notes",
        "created_at",
        "updated_at",
    ],
    "run_policy_snapshots": [
        "id",
        "run_id",
        "project_id",
        "scenario_id",
        "snapshot_json",
        "template_versions_json",
        "created_at",
    ],
}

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


def _policy_rows_digest(db_path: Path) -> str:
    """``inventory_policies`` 逐行内容摘要（证明迁移不改既有表数据）。"""
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM inventory_policies ORDER BY id").fetchall()
    return hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()


def _dir_digest(path: Path) -> dict[str, str]:
    """目录下全部文件的 sha256（用于证明脚本没有写入传入的案例目录）。"""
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


def _count(db_path: Path, table: str) -> int:
    with sqlite3.connect(db_path) as conn:
        return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def _scenario_policy_count(db_path: Path, scenario_id: str) -> int:
    """指定情景的库存策略行数（按 ``scenario_id`` 或 ``scenario_name`` 定位）。"""
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM inventory_policies WHERE scenario_pk = "
            "(SELECT id FROM scenarios WHERE scenario_id = ? OR scenario_name = ? LIMIT 1)",
            (scenario_id, scenario_id),
        ).fetchone()
    return int(row[0])


def _exec(db_path: Path, sql: str) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(sql)
        conn.commit()


def main() -> int:
    src_db = Path(sys.argv[1]).resolve()
    src_cases = Path(sys.argv[2]).resolve()
    assert src_db.exists(), f"旧库不存在: {src_db}"
    assert src_cases.is_dir(), f"案例目录不存在: {src_cases}"

    workdir = Path(tempfile.mkdtemp(prefix="p3c3_three_way_"))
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
    for name in NEW_TABLES:
        assert name not in before["tables"], f"旧库不应已含新表 {name}（否则不是旧库）"
    policy_digest_before = _policy_rows_digest(db_path)
    policy_count = int(before["counts"]["inventory_policies"])
    say(
        f"升级前：共 {len(before['tables'])} 张表，4 张库存策略新表均不存在；"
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
        say("\n[1/3] 升级：旧库首次访问按需建表 + 启动迁移补齐扩展行")
        after_upgrade = snapshot(db_path)
        for name in NEW_TABLES:
            assert name in after_upgrade["tables"], f"新表未按需创建: {name}"
            assert after_upgrade["columns"][name] == EXPECTED_COLUMNS[name], (
                f"{name} 列与预期不一致: {after_upgrade['columns'][name]}"
            )
        say(f"  ✓ 4 张新表已创建，列与预期一致（{', '.join(NEW_TABLES)}）")
        assert_legacy_unchanged(before, after_upgrade, "升级")

        ext = load_inventory_policy_extensions(db_path, project_id, scenario_id)
        scen_policy_count = _scenario_policy_count(db_path, scenario_id)
        assert len(ext) == scen_policy_count, (len(ext), scen_policy_count)
        assert _count(db_path, "inventory_policy_extensions") == policy_count, "全库扩展行数应等于库存策略行数"
        assert set(ext["policy_source"]) == {registry.INHERITED_POLICY_SOURCE}
        assert set(ext["reorder_point_source"]) == {registry.MIGRATED_REORDER_POINT_SOURCE}
        assert set(ext["safety_stock_source"]) == {registry.MIGRATED_SAFETY_STOCK_SOURCE}
        assert set(ext["order_qty_source"]) == {registry.DERIVED_ORDER_QTY_SOURCE}
        assert ext["policy_type"].isna().all()
        assert ext["reorder_point"].isna().all()
        assert (ext["safety_stock"] == 0.0).all()
        assert ext["order_qty"].isna().all()
        say(
            f"  ✓ 迁移补齐扩展行：全库 {policy_count} 行、本情景 {len(ext)} 行；"
            "策略类型留空=继承、再订货点沿用旧 s（migrated）、安全库存 0（migrated_unconfirmed）、"
            "独立批量留空（derived）"
        )
        assert _policy_rows_digest(db_path) == policy_digest_before, "迁移改动了 inventory_policies"
        say("  ✓ inventory_policies 逐行内容摘要未变（迁移不写既有表）")

        again = migrate_inventory_policy_extensions(db_path)
        assert again["created"] == 0, again
        say(f"  ✓ 迁移幂等：再次执行 created=0（扫描情景 {again['scenarios']} 个）")

        summary = client.get(f"{base}/tables-summary")
        assert summary.status_code == 200, summary.text
        names = {item["table_name"] for item in summary.json()["tables"]}
        assert set(NEW_TABLES).isdisjoint(names), "新表不应出现在 tables-summary 契约中"
        say("  ✓ tables-summary 契约不变：不含 4 张配置表")

        assert get_inventory_policy_assignments(db_path, project_id, scenario_id) == []
        assert load_inventory_policy_templates(db_path, project_id) == []
        say("  ✓ 默认值与策略库为空：全局/站点默认默认关闭，旧案例行为不变")

        # ---------------- 2. 删表降级 ----------------
        say("\n[2/3] 删表降级：DROP 4 张新表后既有功能仍可用")
        for name in NEW_TABLES:
            _exec(db_path, f'DROP TABLE "{name}"')
        dropped = snapshot(db_path)
        for name in NEW_TABLES:
            assert name not in dropped["tables"]
        assert_legacy_unchanged(before, dropped, "删表后")

        resp = client.get(f"{base}/tables/inventory_policies?limit=5")
        assert resp.status_code == 200, resp.text
        assert len(resp.json()["rows"]) > 0
        say("  ✓ 既有表预览仍 200 且有数据（缺表不阻塞既有功能）")

        healed = snapshot(db_path)
        for name in NEW_TABLES:
            assert name in healed["tables"], f"访问后未按需重建: {name}"
        assert _count(db_path, "inventory_policy_extensions") == 0
        say("  ✓ 系统在下一次访问时按需重建空表（自愈）；删表会丢失策略配置行，回滚需先备份")
        assert_legacy_unchanged(before, healed, "重建后")

        restored = migrate_inventory_policy_extensions(db_path)
        assert restored["created"] == policy_count, restored
        say(f"  ✓ 重新执行迁移后扩展行恢复（created={restored['created']}）")

        # ---------------- 3. 重建后读写 ----------------
        say("\n[3/3] 重建：扩展行可再次写入、唯一约束生效、运行快照可读写")
        _exec(
            db_path,
            "UPDATE inventory_policy_extensions SET policy_type='rq', policy_source='user_entered',"
            " reorder_point=20.0, reorder_point_source='user_entered',"
            " safety_stock=15.0, safety_stock_source='user_entered',"
            " order_qty=25.0, order_qty_source='user_entered'"
            " WHERE facility_id=(SELECT facility_id FROM inventory_policy_extensions ORDER BY id LIMIT 1)"
            " AND sku_id=(SELECT sku_id FROM inventory_policy_extensions ORDER BY id LIMIT 1)",
        )
        ext2 = load_inventory_policy_extensions(db_path, project_id, scenario_id)
        edited = ext2[ext2["policy_source"] == "user_entered"]
        assert len(edited) == 1, ext2
        row = edited.iloc[0]
        assert row["policy_type"] == "rq"
        assert float(row["reorder_point"]) == 20.0
        assert float(row["safety_stock"]) == 15.0
        assert float(row["order_qty"]) == 25.0
        say(
            f"  ✓ 用户录入写入成功：{row['facility_id']}×{row['sku_id']} → (R,Q)=(20,25)、"
            "安全库存 15，来源标记 user_entered"
        )

        dup_error = False
        try:
            _exec(
                db_path,
                "INSERT INTO inventory_policy_extensions (scenario_pk, facility_id, sku_id,"
                " policy_source, reorder_point_source, safety_stock, safety_stock_source,"
                " order_qty_source, template_code, notes, created_at, updated_at)"
                " SELECT scenario_pk, facility_id, sku_id, policy_source, reorder_point_source,"
                " safety_stock, safety_stock_source, order_qty_source, template_code, notes,"
                " created_at, updated_at FROM inventory_policy_extensions LIMIT 1",
            )
        except sqlite3.IntegrityError:
            dup_error = True
        assert dup_error, "唯一约束未拒绝重复（站点, 产品）扩展行"
        say("  ✓ 唯一约束拒绝重复（情景, 站点, 产品）扩展行")

        save_run_policy_snapshot(
            db_path,
            run_id="RUN_C3_VERIFY",
            project_id=project_id,
            scenario_id=scenario_id,
            snapshot={"combos": [{"facility_id": str(row["facility_id"]), "source": "site_sku"}]},
            template_versions={},
        )
        snap = get_run_policy_snapshot(db_path, "RUN_C3_VERIFY")
        assert snap is not None and snap["snapshot"]["combos"][0]["source"] == "site_sku"
        assert get_run_policy_snapshot(db_path, "RUN_NOT_EXIST") is None
        say("  ✓ 运行快照可写入与读取；缺失运行返回 None")

        with TestClient(create_app(cfg)) as fresh:
            assert fresh.get(f"{base}/tables/inventory_policies?limit=1").status_code == 200
        ext3 = load_inventory_policy_extensions(db_path, project_id, scenario_id)
        assert len(ext3[ext3["policy_source"] == "user_entered"]) == 1
        say("  ✓ 新建应用实例（模拟重启/交接）后用户录入仍在，且迁移未覆盖它")

        final = snapshot(db_path)
        assert_legacy_unchanged(before, final, "全程结束")
        assert _policy_rows_digest(db_path) == policy_digest_before

    for project_id, src_case in src_case_dirs.items():
        assert _dir_digest(src_case) == src_digests[project_id], f"脚本写入了传入的案例目录: {src_case}"
    say("  ✓ 传入的案例目录逐文件哈希未变（脚本只写副本）")

    say("\n结论：升级 / 删表降级 / 重建 三向均通过；既有 16 张表全程零 DDL、零行数变化。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
