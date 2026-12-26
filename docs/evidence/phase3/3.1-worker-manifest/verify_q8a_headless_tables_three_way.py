"""Phase 3 / 3.1 Q8-A 真实旧库副本三向验证（升级 → 回滚 → 重建）。

在真实 ``output/project.sqlite`` 的**临时副本**上执行，**绝不写原件**（脚本末尾校验原件
sha256 / 大小 / mtime 未变）。验证口径：

1. **升级**：``init_project_db``（``Base.metadata.create_all``）补齐 3 张 headless 新表
   （``headless_jobs`` / ``headless_batches`` / ``headless_batch_items``）；既有表的
   DDL / 列 / 索引 / 行数 / 逐表内容摘要**零变化**；新表初始为空、列清单与规格一致、
   ``idempotency_key`` 唯一索引在位；新表读写往返与幂等（重复提交同一 ``idempotency_key``
   返回同一 ``job_id``）可用。若该旧库副本尚未升级到 2.5a 的 NO-L2/L3 规范表，
   ``create_all`` 会按**既有行为**一并幂等补齐（同样只增新表、不改既有表列），本脚本如实记录。
2. **回滚**：手工 ``DROP`` 本次升级新增的全部表后，库与升级前基线**逐字节等价**（含索引），
   既有读取链路可用。
3. **重建**：再次 ``init_project_db`` 幂等补回同一批空表，既有表仍零变化。

运行：``PYTHONPATH=C:\\AI\\Anylo python docs/evidence/phase3/3.1-worker-manifest/verify_q8a_headless_tables_three_way.py``
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.storage.repository import (  # noqa: E402
    add_headless_batch_item,
    create_headless_batch,
    create_headless_job,
    fail_stale_headless_jobs,
    find_headless_job_by_idempotency_key,
    get_headless_job,
    init_project_db,
    list_headless_jobs,
    load_bundle_from_db,
    update_headless_job,
)

SRC_DB = ROOT / "output" / "project.sqlite"
EVIDENCE_DIR = Path(__file__).resolve().parent

NEW_TABLES: tuple[str, ...] = ("headless_jobs", "headless_batches", "headless_batch_items")

EXPECTED_COLUMNS: dict[str, list[str]] = {
    "headless_jobs": [
        "job_id",
        "batch_id",
        "job_type",
        "status",
        "idempotency_key",
        "pid",
        "timeout_seconds",
        "max_threads",
        "artifact_dir",
        "manifest_path",
        "error_code",
        "error_message",
        "created_at",
        "started_at",
        "finished_at",
    ],
    "headless_batches": [
        "batch_id",
        "batch_type",
        "status",
        "total_items",
        "idempotency_key",
        "created_at",
        "started_at",
        "finished_at",
    ],
    "headless_batch_items": ["id", "batch_id", "job_id", "sequence"],
}


# ---------------------------------------------------------------------------
# 快照工具
# ---------------------------------------------------------------------------
def _file_fingerprint(path: Path) -> dict[str, Any]:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    stat = path.stat()
    return {
        "sha256": digest.hexdigest(),
        "size_bytes": int(stat.st_size),
        "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
    }


def _snapshot(db: Path) -> dict[str, dict[str, Any]]:
    """逐表快照：DDL + 列 + 索引 + 行数 + 内容摘要（按 rowid 排序，列名与取值全部参与）。"""
    out: dict[str, dict[str, Any]] = {}
    with closing(sqlite3.connect(db)) as conn:
        names = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        ]
        for name in names:
            ddl = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()[0]
            cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{name}")')]
            indexes = [
                {
                    "name": r[1],
                    "unique": bool(r[2]),
                    "origin": r[3],
                    "columns": [
                        item[2]
                        for item in conn.execute(f'PRAGMA index_info("{r[1]}")').fetchall()
                    ],
                }
                for r in conn.execute(f'PRAGMA index_list("{name}")').fetchall()
            ]
            count = int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
            digest = hashlib.sha256()
            digest.update(json.dumps(cols, ensure_ascii=False).encode("utf-8"))
            for row in conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid'):
                digest.update(repr(tuple(row)).encode("utf-8"))
            out[name] = {
                "columns": cols,
                "ddl": ddl,
                "indexes": indexes,
                "row_count": count,
                "content_sha256": digest.hexdigest(),
            }
    return out


def _diff(before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """返回 ``{差异类型: [表名]}``；空 dict 表示两快照完全一致。"""
    diff: dict[str, list[str]] = {
        "missing_after": sorted(set(before) - set(after)),
        "added_after": sorted(set(after) - set(before)),
        "ddl_changed": [],
        "columns_changed": [],
        "indexes_changed": [],
        "row_count_changed": [],
        "content_changed": [],
    }
    for name in sorted(set(before) & set(after)):
        b, a = before[name], after[name]
        if b["ddl"] != a["ddl"]:
            diff["ddl_changed"].append(name)
        if b["columns"] != a["columns"]:
            diff["columns_changed"].append(name)
        if b["indexes"] != a["indexes"]:
            diff["indexes_changed"].append(name)
        if b["row_count"] != a["row_count"]:
            diff["row_count_changed"].append(name)
        if b["content_sha256"] != a["content_sha256"]:
            diff["content_changed"].append(name)
    return {k: v for k, v in diff.items() if v}


def _assert(cond: bool, message: str, failures: list[str]) -> None:
    if not cond:
        failures.append(message)


def _existing_diff(diff: dict[str, list[str]]) -> dict[str, list[str]]:
    return {k: v for k, v in diff.items() if k != "added_after"}


def _first_project_scenario(db: Path) -> tuple[str, str]:
    with closing(sqlite3.connect(db)) as conn:
        project_id = conn.execute("SELECT project_id FROM projects ORDER BY project_id").fetchone()
        if project_id is None:
            return "", ""
        scenario_id = conn.execute(
            "SELECT scenario_id FROM scenarios ORDER BY id LIMIT 1"
        ).fetchone()
        return str(project_id[0]), str(scenario_id[0]) if scenario_id else ""


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    if not SRC_DB.exists():
        print(f"缺少真实工程库: {SRC_DB}", file=sys.stderr)
        return 2

    src_before = _file_fingerprint(SRC_DB)
    failures: list[str] = []
    report: dict[str, Any] = {
        "generated_at": datetime.now(tz=timezone.utc).isoformat(),
        "source_db": str(SRC_DB.relative_to(ROOT)).replace("\\", "/"),
        "source_fingerprint_before": src_before,
        "new_tables": list(NEW_TABLES),
    }

    with tempfile.TemporaryDirectory(prefix="anylo_q8a_headless_") as tmp:
        copy_db = Path(tmp) / "project_copy.sqlite"
        shutil.copy2(SRC_DB, copy_db)

        # ---- 基线（升级前）----
        baseline = _snapshot(copy_db)
        report["baseline_table_count"] = len(baseline)
        report["baseline_new_tables_present"] = [n for n in NEW_TABLES if n in baseline]
        _assert(
            not report["baseline_new_tables_present"],
            f"升级前旧库已存在 headless 新表: {report['baseline_new_tables_present']}",
            failures,
        )
        project_id, scenario_id = _first_project_scenario(copy_db)
        report["probe_project_id"] = project_id
        report["probe_scenario_id"] = scenario_id

        # ---- ① 升级：只增新表，既有表零变化 ----
        engine = init_project_db(copy_db)
        engine.dispose()
        upgraded = _snapshot(copy_db)
        upgrade_diff = _diff(baseline, upgraded)
        added_tables = sorted(upgrade_diff.get("added_after", []))
        report["upgrade"] = {
            "added_tables": added_tables,
            "headless_tables_added": [n for n in NEW_TABLES if n in added_tables],
            "other_orm_tables_added": [n for n in added_tables if n not in NEW_TABLES],
            "other_orm_tables_note": (
                "本旧库副本尚未升级到 2.5a 的 NO-L2/L3 规范表，create_all 按既有行为幂等补齐；"
                "这些表与 headless 新表一样都是「只增新表」，不改动任何既有表列。"
            ),
            "existing_table_diff": _existing_diff(upgrade_diff),
            "table_count_after": len(upgraded),
        }
        _assert(
            set(NEW_TABLES) <= set(added_tables),
            f"升级未补齐 3 张 headless 新表: {added_tables}",
            failures,
        )
        _assert(
            not _existing_diff(upgrade_diff),
            f"升级改动了既有表: {_existing_diff(upgrade_diff)}",
            failures,
        )
        for name in NEW_TABLES:
            _assert(
                upgraded[name]["columns"] == EXPECTED_COLUMNS[name],
                f"{name} 列清单与规格不一致: {upgraded[name]['columns']}",
                failures,
            )
        for name in added_tables:
            _assert(upgraded[name]["row_count"] == 0, f"{name} 升级后应为空表", failures)
        job_indexes = {item["name"]: item for item in upgraded["headless_jobs"]["indexes"]}
        unique_key_indexes = [
            item
            for item in job_indexes.values()
            if item["unique"] and item["columns"] == ["idempotency_key"]
        ]
        _assert(bool(unique_key_indexes), "headless_jobs 缺少 idempotency_key 唯一索引", failures)
        report["upgrade"]["idempotency_unique_index"] = (
            unique_key_indexes[0]["name"] if unique_key_indexes else None
        )

        # ---- 新表读写往返 + 幂等 ----
        batch = create_headless_batch(copy_db, batch_id="BATCH_Q8A", total_items=1)
        created = create_headless_job(
            copy_db,
            job_id="JOB_Q8A_1",
            job_type="NO_SOLVE",
            batch_id="BATCH_Q8A",
            idempotency_key="idem-q8a-1",
            timeout_seconds=30.0,
            max_threads=2,
            artifact_dir="runs/headless/JOB_Q8A_1",
            manifest_path="runs/headless/JOB_Q8A_1/run_manifest.json",
        )
        duplicate = create_headless_job(
            copy_db,
            job_id="JOB_Q8A_DUP",
            job_type="NO_SOLVE",
            idempotency_key="idem-q8a-1",
        )
        add_headless_batch_item(copy_db, batch_id="BATCH_Q8A", job_id="JOB_Q8A_1", sequence=0)
        updated = update_headless_job(copy_db, "JOB_Q8A_1", status="RUNNING", pid=4321)
        read_back = get_headless_job(copy_db, "JOB_Q8A_1")
        by_key = find_headless_job_by_idempotency_key(copy_db, "idem-q8a-1")
        stale = fail_stale_headless_jobs(copy_db)
        after_stale = get_headless_job(copy_db, "JOB_Q8A_1")
        report["round_trip"] = {
            "batch_created": batch["created"],
            "job_created": created["created"],
            "duplicate_created": duplicate["created"],
            "duplicate_job_id": duplicate["job_id"],
            "updated_status": updated["status"] if updated else None,
            "updated_pid": updated["pid"] if updated else None,
            "read_back_status": read_back["status"] if read_back else None,
            "found_by_idempotency_key": by_key["job_id"] if by_key else None,
            "stale_marked_failed": stale,
            "status_after_stale_sweep": after_stale["status"] if after_stale else None,
            "error_code_after_stale_sweep": after_stale["error_code"] if after_stale else None,
            "job_count": len(list_headless_jobs(copy_db)),
        }
        _assert(created["created"] is True, "首次提交应新建任务", failures)
        _assert(duplicate["created"] is False, "相同幂等键重复提交不应新建任务", failures)
        _assert(duplicate["job_id"] == "JOB_Q8A_1", "幂等命中应返回同一 job_id", failures)
        _assert(read_back is not None and read_back["status"] == "RUNNING", "状态改写未生效", failures)
        _assert(by_key is not None and by_key["job_id"] == "JOB_Q8A_1", "幂等键查询失败", failures)
        _assert(stale == 1, f"残留任务清扫应命中 1 行，实际 {stale}", failures)
        _assert(
            after_stale is not None and after_stale["status"] == "FAILED",
            "残留 RUNNING 任务应被标记为 FAILED",
            failures,
        )
        _assert(
            after_stale is not None and after_stale["error_code"] == "PROCESS_INTERRUPTED",
            "残留任务应记录 PROCESS_INTERRUPTED",
            failures,
        )

        # ---- ② 回滚：DROP 本次升级新增的全部表后与基线完全一致 ----
        with closing(sqlite3.connect(copy_db)) as conn:
            for name in added_tables:
                conn.execute(f'DROP TABLE "{name}"')
            conn.commit()
        rolled_back = _snapshot(copy_db)
        rollback_diff = _diff(baseline, rolled_back)
        report["rollback"] = {
            "dropped_tables": added_tables,
            "diff_vs_baseline": rollback_diff,
            "identical_to_baseline": not rollback_diff,
            "table_count": len(rolled_back),
        }
        _assert(not rollback_diff, f"回滚后与升级前基线不一致: {rollback_diff}", failures)
        if project_id and scenario_id:
            bundle_after = load_bundle_from_db(copy_db, project_id, scenario_id)
            _assert(not bundle_after.sites.empty, "回滚后既有读取链路异常", failures)
            report["rollback"]["existing_read_chain_ok"] = not bundle_after.sites.empty

        # ---- ③ 重建：再次升级幂等 ----
        engine = init_project_db(copy_db)
        engine.dispose()
        rebuilt = _snapshot(copy_db)
        rebuild_diff = _diff(baseline, rebuilt)
        rebuild_added = sorted(rebuild_diff.get("added_after", []))
        report["rebuild"] = {
            "added_tables": rebuild_added,
            "existing_table_diff": _existing_diff(rebuild_diff),
            "table_count_after": len(rebuilt),
            "new_tables_empty": all(rebuilt[n]["row_count"] == 0 for n in rebuild_added),
        }
        _assert(
            rebuild_added == added_tables,
            f"重建新增表应与首次升级一致: {rebuild_added} vs {added_tables}",
            failures,
        )
        _assert(
            not _existing_diff(rebuild_diff),
            f"重建改动了既有表: {_existing_diff(rebuild_diff)}",
            failures,
        )
        _assert(report["rebuild"]["new_tables_empty"], "重建后新表应为空", failures)

    src_after = _file_fingerprint(SRC_DB)
    report["source_fingerprint_after"] = src_after
    report["source_untouched"] = src_before == src_after
    _assert(src_before == src_after, "原件被改动（应只在临时副本上操作）", failures)

    report["failures"] = failures
    report["passed"] = not failures

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    json_path = EVIDENCE_DIR / "q8a-headless-tables-three-way.json"
    md_path = EVIDENCE_DIR / "q8a-headless-tables-three-way.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    lines = [
        "# Phase 3 / 3.1 Q8-A 真实旧库副本三向验证报告（headless 新表）",
        "",
        f"- 生成时间（UTC）：{report['generated_at']}",
        f"- 原件：`{report['source_db']}`（sha256 `{src_before['sha256'][:16]}…`，"
        f"{src_before['size_bytes']} 字节）",
        f"- 原件未被改动：**{'是' if report['source_untouched'] else '否'}**（全部操作在临时副本上执行）",
        f"- 结论：**{'通过' if report['passed'] else '未通过'}**",
        "",
        "## ① 升级（只增新表，既有表零变化）",
        "",
        f"- 基线表数 {report['baseline_table_count']} → 升级后 {report['upgrade']['table_count_after']}",
        f"- headless 新表（{len(report['upgrade']['headless_tables_added'])}）："
        f"{', '.join(report['upgrade']['headless_tables_added'])}",
        f"- 同批幂等补齐的既有 ORM 表（{len(report['upgrade']['other_orm_tables_added'])}）："
        f"{', '.join(report['upgrade']['other_orm_tables_added']) or '无'}",
        f"  - 说明：{report['upgrade']['other_orm_tables_note']}",
        f"- 既有表差异（DDL / 列 / 索引 / 行数 / 内容摘要）："
        f"{report['upgrade']['existing_table_diff'] or '无（全等）'}",
        f"- `idempotency_key` 唯一索引：`{report['upgrade']['idempotency_unique_index']}`",
        "",
        "## 新表读写往返与幂等",
        "",
        f"- 首次提交新建任务：{report['round_trip']['job_created']}；"
        f"相同幂等键重复提交新建：{report['round_trip']['duplicate_created']}"
        f"（返回 `{report['round_trip']['duplicate_job_id']}`）",
        f"- 状态改写 → `{report['round_trip']['updated_status']}` / pid `{report['round_trip']['updated_pid']}`；"
        f"读回 `{report['round_trip']['read_back_status']}`",
        f"- 残留任务清扫命中 {report['round_trip']['stale_marked_failed']} 行 → "
        f"`{report['round_trip']['status_after_stale_sweep']}` / "
        f"`{report['round_trip']['error_code_after_stale_sweep']}`",
        "",
        "## ② 回滚（DROP 本次升级新增的全部表）",
        "",
        f"- 已 DROP（{len(report['rollback']['dropped_tables'])}）："
        f"{', '.join(report['rollback']['dropped_tables'])}",
        f"- 与升级前基线对比：{report['rollback']['diff_vs_baseline'] or '无差异（含索引，逐表全等）'}",
        f"- 表数：{report['rollback']['table_count']}；既有读取链路可用："
        f"{'是' if report['rollback'].get('existing_read_chain_ok') else '未验证'}",
        "",
        "## ③ 重建（再次升级，幂等）",
        "",
        f"- 补回新表（{len(report['rebuild']['added_tables'])}）："
        f"{', '.join(report['rebuild']['added_tables'])}",
        f"- 既有表差异：{report['rebuild']['existing_table_diff'] or '无'}",
        f"- 新表为空：{'是' if report['rebuild']['new_tables_empty'] else '否'}",
        "",
    ]
    if failures:
        lines += ["## 失败项", ""] + [f"- {item}" for item in failures] + [""]
    md_path.write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps({"passed": report["passed"], "failures": failures}, ensure_ascii=False, indent=2))
    print(f"证据已落盘: {json_path.relative_to(ROOT)} / {md_path.relative_to(ROOT)}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
