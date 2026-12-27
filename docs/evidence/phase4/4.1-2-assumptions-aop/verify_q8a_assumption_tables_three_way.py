"""Phase 4 / 4.1-2 Q8-A 真实旧库副本三向验证（升级 → 回滚 → 重建）。

在真实 ``output/project.sqlite`` 的**临时副本**上执行，**绝不写原件**（脚本末尾校验原件
sha256 / 大小 / mtime 未变）。验证口径：

1. **升级**：``init_project_db``（``Base.metadata.create_all``）幂等补齐 4 张 4.1-2 新表
   （``business_assumption_sets`` / ``business_assumptions`` / ``aop_targets`` /
   ``assumption_set_confirmations``）；既有表 DDL / 列 / 索引 / 行数 / 逐表内容摘要**零变化**；
   新表初始为空且列清单与 ORM 规格一致。
2. **读写往返与门禁**：假设集落库 → 未确认 ``NOT_CONFIRMED`` → 确认 ``OK`` →
   确认后修改 ``DATA_CHANGED``（无任何绕过）；既有表在写入后仍零变化。
3. **回滚**：手工 ``DROP`` 本次升级新增的全部表后，库与升级前基线**逐字节等价**（含索引）。
4. **重建**：再次 ``init_project_db`` 幂等补回同一批空表，既有表仍零变化。

运行：``PYTHONPATH=C:\\AI\\Anylo python docs/evidence/phase4/4.1-2-assumptions-aop/verify_q8a_assumption_tables_three_way.py``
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

from engine.assumption_gate import (  # noqa: E402
    confirm_assumption_set,
    evaluate_assumption_gate,
    normalize_assumption_frames,
)
from engine.storage.repository import (  # noqa: E402
    get_assumption_set_confirmation,
    init_project_db,
    load_business_assumption_set,
    save_business_assumption_set,
)

SRC_DB = ROOT / "output" / "project.sqlite"
EVIDENCE_DIR = Path(__file__).resolve().parent

NEW_TABLES: tuple[str, ...] = (
    "business_assumption_sets",
    "business_assumptions",
    "aop_targets",
    "assumption_set_confirmations",
)

EXPECTED_COLUMNS: dict[str, list[str]] = {
    "business_assumption_sets": [
        "id",
        "project_id",
        "scenario_id",
        "assumption_set_id",
        "name",
        "description",
        "version",
        "status",
        "created_at",
        "updated_at",
    ],
    "business_assumptions": [
        "id",
        "project_id",
        "scenario_id",
        "assumption_set_id",
        "assumption_type",
        "scope",
        "target_id",
        "multiplier",
        "note",
        "source",
    ],
    "aop_targets": [
        "id",
        "project_id",
        "scenario_id",
        "assumption_set_id",
        "metric",
        "target_value",
        "period",
        "note",
    ],
    "assumption_set_confirmations": [
        "id",
        "project_id",
        "scenario_id",
        "assumption_set_id",
        "version_hash",
        "validation_summary_json",
        "confirmed_at",
    ],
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
    """逐表快照：DDL + 列 + 索引 + 行数 + 内容摘要（按 rowid 排序）。"""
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


def _existing_diff(diff: dict[str, list[str]]) -> dict[str, list[str]]:
    return {k: v for k, v in diff.items() if k != "added_after"}


def _assert(cond: bool, message: str, failures: list[str]) -> None:
    if not cond:
        failures.append(message)


def _payload(multiplier: float) -> dict[str, Any]:
    return {
        "assumption_set": {
            "project_id": "P_Q8A",
            "scenario_id": "BASE",
            "assumption_set_id": "AS_Q8A",
            "name": "Q8-A 三向验证假设集",
        },
        "assumptions": [
            {
                "assumption_set_id": "AS_Q8A",
                "assumption_type": "RAW_MATERIAL_PRICE",
                "scope": "GLOBAL",
                "target_id": "*",
                "multiplier": multiplier,
            }
        ],
        "aop_targets": [
            {"assumption_set_id": "AS_Q8A", "metric": "revenue_cny", "target_value": 1000.0},
            {"assumption_set_id": "AS_Q8A", "metric": "otif_ratio", "target_value": 0.95},
        ],
    }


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

    with tempfile.TemporaryDirectory(prefix="anylo_q8a_assumptions_") as tmp:
        copy_db = Path(tmp) / "project_copy.sqlite"
        shutil.copy2(SRC_DB, copy_db)

        # ---- 基线（升级前）----
        baseline = _snapshot(copy_db)
        report["baseline_table_count"] = len(baseline)
        report["baseline_new_tables_present"] = [n for n in NEW_TABLES if n in baseline]
        _assert(
            not report["baseline_new_tables_present"],
            f"升级前旧库已存在 4.1-2 新表: {report['baseline_new_tables_present']}",
            failures,
        )

        # ---- ① 升级：只增新表，既有表零变化 ----
        engine = init_project_db(copy_db)
        engine.dispose()
        upgraded = _snapshot(copy_db)
        upgrade_diff = _diff(baseline, upgraded)
        added_tables = sorted(upgrade_diff.get("added_after", []))
        report["upgrade"] = {
            "added_tables": added_tables,
            "assumption_tables_added": [n for n in NEW_TABLES if n in added_tables],
            "other_orm_tables_added": [n for n in added_tables if n not in NEW_TABLES],
            "existing_table_diff": _existing_diff(upgrade_diff),
            "table_count_after": len(upgraded),
        }
        _assert(
            set(NEW_TABLES) <= set(added_tables),
            f"升级未补齐 4 张 4.1-2 新表: {added_tables}",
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

        # ---- 读写往返 + 确认门禁（无绕过）----
        frames, normalization_report = normalize_assumption_frames(_payload(1.15))
        _assert(
            not normalization_report.blocking,
            f"夹具载荷应零 ERROR: {normalization_report.to_dict()}",
            failures,
        )
        saved = save_business_assumption_set(copy_db, "P_Q8A", "BASE", "AS_Q8A", frames=frames)
        loaded = load_business_assumption_set(copy_db, "P_Q8A", "BASE", "AS_Q8A")
        pending = evaluate_assumption_gate(copy_db, "P_Q8A", "BASE", "AS_Q8A")
        confirmed = confirm_assumption_set(copy_db, "P_Q8A", "BASE", "AS_Q8A")
        ready = evaluate_assumption_gate(copy_db, "P_Q8A", "BASE", "AS_Q8A")

        changed_frames, _ = normalize_assumption_frames(_payload(1.4))
        save_business_assumption_set(copy_db, "P_Q8A", "BASE", "AS_Q8A", frames=changed_frames)
        stale = evaluate_assumption_gate(copy_db, "P_Q8A", "BASE", "AS_Q8A")

        after_write = _snapshot(copy_db)
        write_diff = _existing_diff(_diff(baseline, after_write))

        report["round_trip"] = {
            "saved": saved,
            "loaded_assumptions": (
                len(loaded["business_assumptions"]) if loaded is not None else None
            ),
            "loaded_aop_targets": len(loaded["aop_targets"]) if loaded is not None else None,
            "pending": {"reason_code": pending.reason_code, "status_code": pending.status_code},
            "confirmed": {
                "reason_code": confirmed.reason_code,
                "status_code": confirmed.status_code,
                "version_hash": confirmed.version_hash,
            },
            "after_confirm": {"reason_code": ready.reason_code, "status_code": ready.status_code},
            "after_modify": {"reason_code": stale.reason_code, "status_code": stale.status_code},
            "confirmation_row_present": get_assumption_set_confirmation(
                copy_db, "P_Q8A", "BASE", "AS_Q8A"
            )
            is not None,
            "existing_table_diff_after_write": write_diff,
        }
        _assert(saved["assumptions"] == 1 and saved["aop_targets"] == 2, "写入行数不符", failures)
        _assert(
            pending.reason_code == "NOT_CONFIRMED" and pending.status_code == 409,
            f"未确认应 409 NOT_CONFIRMED，实际 {pending.reason_code}/{pending.status_code}",
            failures,
        )
        _assert(
            confirmed.passed and confirmed.status_code == 200,
            f"确认应 200 OK，实际 {confirmed.reason_code}/{confirmed.status_code}",
            failures,
        )
        _assert(
            ready.passed and ready.version_hash == confirmed.version_hash,
            "确认后门禁应放行且哈希一致",
            failures,
        )
        _assert(
            stale.reason_code == "DATA_CHANGED" and stale.status_code == 409,
            f"确认后修改应 409 DATA_CHANGED，实际 {stale.reason_code}/{stale.status_code}",
            failures,
        )
        _assert(not write_diff, f"写入假设集改动了既有表: {write_diff}", failures)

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
    json_path = EVIDENCE_DIR / "q8a-assumption-tables-three-way.json"
    md_path = EVIDENCE_DIR / "q8a-assumption-tables-three-way.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    lines = [
        "# Phase 4 / 4.1-2 Q8-A 真实旧库副本三向验证报告（商业假设台账 + AOP 目标）",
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
        f"- 4.1-2 新表（{len(report['upgrade']['assumption_tables_added'])}）："
        f"{', '.join(report['upgrade']['assumption_tables_added'])}",
        f"- 同批幂等补齐的既有 ORM 表（{len(report['upgrade']['other_orm_tables_added'])}）："
        f"{', '.join(report['upgrade']['other_orm_tables_added']) or '无'}",
        f"- 既有表差异（DDL / 列 / 索引 / 行数 / 内容摘要）："
        f"{report['upgrade']['existing_table_diff'] or '无（全等）'}",
        "",
        "## 读写往返与确认门禁（无绕过）",
        "",
        f"- 写入：{report['round_trip']['saved']}",
        f"- 未确认：{report['round_trip']['pending']}；确认：{report['round_trip']['confirmed']}",
        f"- 确认后评估：{report['round_trip']['after_confirm']}；"
        f"确认后修改：{report['round_trip']['after_modify']}",
        f"- 写入后既有表差异：{report['round_trip']['existing_table_diff_after_write'] or '无（全等）'}",
        "",
        "## ② 回滚（DROP 本次升级新增的全部表）",
        "",
        f"- 已 DROP（{len(report['rollback']['dropped_tables'])}）："
        f"{', '.join(report['rollback']['dropped_tables'])}",
        f"- 与升级前基线对比：{report['rollback']['diff_vs_baseline'] or '无差异（含索引，逐表全等）'}",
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
