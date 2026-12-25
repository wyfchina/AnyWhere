"""2.5a Q8-A 真实旧库副本三向验证（升级 → 回滚 → 重建）。

在真实 ``output/project.sqlite`` 的**临时副本**上执行，**绝不写原件**（脚本末尾校验原件
sha256 / 大小 / mtime 未变）。验证口径：

1. **升级**：``init_project_db`` 只补 11 张 NO-L2/L3 新表；39 张既有表的 DDL、行数与
   逐表内容摘要**零变化**；新表列为 ``id + scenario_pk + 规范字段模型字段`` 且初始为空；
   新表情景级读写往返可用；11 张新表已进入输入快照哈希（写入即改变哈希）。
2. **回滚**：手工 ``DROP`` 11 张新表后，库与升级前基线**逐字节等价**（DDL / 行数 / 内容摘要全等），
   既有读写链路不受影响。
3. **重建**：再次 ``init_project_db`` 幂等补回 11 张空表，既有表仍零变化。

运行：``PYTHONPATH=C:\\AI\\Anylo python docs/evidence/phase2/no-cutover/verify_q8a_no_tables_three_way.py``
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

from engine import schema_registry as registry  # noqa: E402
from engine.run_gate import HASH_VERSION, compute_input_data_hash, evaluate_run_gate  # noqa: E402
from engine.storage.repository import (  # noqa: E402
    NO_SCENARIO_TABLE_NAMES,
    init_project_db,
    load_bundle_from_db,
    load_no_scenario_table,
    update_no_scenario_table_in_db,
)

SRC_DB = ROOT / "output" / "project.sqlite"
EVIDENCE_DIR = Path(__file__).resolve().parent
PROJECT_ID = "LOK_223"
SCENARIO_ID = "LOK_223_Baseline"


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
    """逐表快照：DDL + 行数 + 内容摘要（按 rowid 排序，列名与取值全部参与）。"""
    out: dict[str, dict[str, Any]] = {}
    with closing(sqlite3.connect(db)) as conn:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        for name in names:
            ddl = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()[0]
            cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{name}")')]
            count = int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
            digest = hashlib.sha256()
            digest.update(json.dumps(cols, ensure_ascii=False).encode("utf-8"))
            for row in conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid'):
                digest.update(repr(tuple(row)).encode("utf-8"))
            out[name] = {
                "columns": cols,
                "ddl": ddl,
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
        "row_count_changed": [],
        "content_changed": [],
        "columns_changed": [],
    }
    for name in sorted(set(before) & set(after)):
        b, a = before[name], after[name]
        if b["ddl"] != a["ddl"]:
            diff["ddl_changed"].append(name)
        if b["columns"] != a["columns"]:
            diff["columns_changed"].append(name)
        if b["row_count"] != a["row_count"]:
            diff["row_count_changed"].append(name)
        if b["content_sha256"] != a["content_sha256"]:
            diff["content_changed"].append(name)
    return {k: v for k, v in diff.items() if v}


def _assert(cond: bool, message: str, failures: list[str]) -> None:
    if not cond:
        failures.append(message)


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
        "hash_version": HASH_VERSION,
        "source_db": str(SRC_DB.relative_to(ROOT)).replace("\\", "/"),
        "source_fingerprint_before": src_before,
        "project_id": PROJECT_ID,
        "scenario_id": SCENARIO_ID,
        "new_tables": list(NO_SCENARIO_TABLE_NAMES),
    }

    with tempfile.TemporaryDirectory(prefix="anylo_q8a_") as tmp:
        copy_db = Path(tmp) / "project_copy.sqlite"
        shutil.copy2(SRC_DB, copy_db)

        # ---- 基线（升级前）----
        baseline = _snapshot(copy_db)
        report["baseline_table_count"] = len(baseline)
        report["baseline_new_tables_present"] = [n for n in NO_SCENARIO_TABLE_NAMES if n in baseline]

        # ---- ① 升级：只补 11 张新表 ----
        engine = init_project_db(copy_db)
        engine.dispose()
        upgraded = _snapshot(copy_db)
        upgrade_diff = _diff(baseline, upgraded)
        report["upgrade"] = {
            "added_tables": upgrade_diff.get("added_after", []),
            "existing_table_diff": {
                k: v for k, v in upgrade_diff.items() if k != "added_after"
            },
            "table_count_after": len(upgraded),
        }
        _assert(
            sorted(upgrade_diff.get("added_after", [])) == sorted(NO_SCENARIO_TABLE_NAMES),
            f"升级新增表不等于 11 张 NO 表: {upgrade_diff.get('added_after')}",
            failures,
        )
        _assert(
            not {k: v for k, v in upgrade_diff.items() if k != "added_after"},
            f"升级改动了既有表: {upgrade_diff}",
            failures,
        )
        for name in NO_SCENARIO_TABLE_NAMES:
            expected_cols = ["id", "scenario_pk"] + [f.name for f in registry.get_table(name).fields]
            _assert(
                upgraded[name]["columns"] == expected_cols,
                f"{name} 列清单与规范字段模型不一致: {upgraded[name]['columns']}",
                failures,
            )
            _assert(upgraded[name]["row_count"] == 0, f"{name} 升级后应为空表", failures)

        # ---- 情景级读写往返 + 哈希覆盖（真实库的真实情景）----
        bundle = load_bundle_from_db(copy_db, PROJECT_ID, SCENARIO_ID)
        site_id = str(bundle.sites["site_id"].iloc[0])
        sku_id = str(bundle.products["sku_id"].iloc[0])
        h0 = compute_input_data_hash(copy_db, PROJECT_ID, SCENARIO_ID)

        row_l2 = {
            "site_id": site_id,
            "inclusion_type": "CONSIDER",
            "initially_open": True,
            "initial_cost": 0.0,
            "closing_cost": 0.0,
            "other_cost_per_day": 0.0,
        }
        res_l2 = update_no_scenario_table_in_db(copy_db, PROJECT_ID, SCENARIO_ID, "site_facility_options", [row_l2])
        row_l3 = {
            "rule_id": "Q8A_EVIDENCE_MOQ",
            "rule_type": "MOQ",
            "enabled": True,
            "sku_ids": json.dumps([sku_id]),
            "min_qty": 1.0,
        }
        res_l3 = update_no_scenario_table_in_db(copy_db, PROJECT_ID, SCENARIO_ID, "no_business_rules", [row_l3])
        loaded_l2 = load_no_scenario_table(copy_db, PROJECT_ID, SCENARIO_ID, "site_facility_options")
        loaded_l3 = load_no_scenario_table(copy_db, PROJECT_ID, SCENARIO_ID, "no_business_rules")
        h1 = compute_input_data_hash(copy_db, PROJECT_ID, SCENARIO_ID)
        report["round_trip"] = {
            "site_facility_options": {
                "saved": res_l2["saved"],
                "row_count": res_l2["row_count"],
                "read_back_rows": loaded_l2.to_dict("records"),
            },
            "no_business_rules": {
                "saved": res_l3["saved"],
                "row_count": res_l3["row_count"],
                "read_back_rows": loaded_l3.to_dict("records"),
            },
            "hash_before_write": h0,
            "hash_after_write": h1,
            "hash_changed_by_new_table_write": h0 != h1,
        }
        _assert(res_l2["saved"] and res_l3["saved"], "新表情景级写入失败", failures)
        _assert(loaded_l2["site_id"].tolist() == [site_id], "site_facility_options 读回不一致", failures)
        _assert(loaded_l3["rule_id"].tolist() == ["Q8A_EVIDENCE_MOQ"], "no_business_rules 读回不一致", failures)
        _assert(h0 != h1, "写入新表未改变输入快照哈希（门禁未覆盖新表）", failures)

        # 门禁判定（新表有行时）
        gate_with_rows = evaluate_run_gate(copy_db, PROJECT_ID, SCENARIO_ID)
        report["gate_with_rows"] = {
            "reason_code": gate_with_rows.reason_code,
            "status_code": gate_with_rows.status_code,
            "error_count": gate_with_rows.error_count,
            "warning_count": gate_with_rows.warning_count,
            "issues_from_new_tables": [
                i for i in gate_with_rows.report["issues"] if i["table"] in NO_SCENARIO_TABLE_NAMES
            ],
        }
        _assert(
            not report["gate_with_rows"]["issues_from_new_tables"],
            "合法新表行不应产生校验问题",
            failures,
        )

        # 清空新表，回到「升级后无新表数据」状态
        for name in ("site_facility_options", "no_business_rules"):
            res = update_no_scenario_table_in_db(copy_db, PROJECT_ID, SCENARIO_ID, name, [])
            _assert(res["saved"] is True, f"清空 {name} 失败: {res['errors']}", failures)
        h2 = compute_input_data_hash(copy_db, PROJECT_ID, SCENARIO_ID)
        _assert(h2 == h0, "清空新表后哈希应回到写入前", failures)
        report["round_trip"]["hash_after_clear"] = h2
        report["round_trip"]["hash_restored_after_clear"] = h2 == h0

        # ---- ② 回滚：DROP 11 张新表后与基线完全一致 ----
        with closing(sqlite3.connect(copy_db)) as conn:
            for name in NO_SCENARIO_TABLE_NAMES:
                conn.execute(f'DROP TABLE "{name}"')
            conn.commit()
        rolled_back = _snapshot(copy_db)
        rollback_diff = _diff(baseline, rolled_back)
        report["rollback"] = {
            "diff_vs_baseline": rollback_diff,
            "identical_to_baseline": not rollback_diff,
            "table_count": len(rolled_back),
        }
        _assert(not rollback_diff, f"回滚后与升级前基线不一致: {rollback_diff}", failures)
        bundle_after = load_bundle_from_db(copy_db, PROJECT_ID, SCENARIO_ID)
        _assert(not bundle_after.sites.empty, "回滚后既有读取链路异常", failures)

        # ---- ③ 重建：再次升级幂等 ----
        engine = init_project_db(copy_db)
        engine.dispose()
        rebuilt = _snapshot(copy_db)
        rebuild_diff = _diff(baseline, rebuilt)
        report["rebuild"] = {
            "added_tables": rebuild_diff.get("added_after", []),
            "existing_table_diff": {k: v for k, v in rebuild_diff.items() if k != "added_after"},
            "table_count_after": len(rebuilt),
            "new_tables_empty": all(rebuilt[n]["row_count"] == 0 for n in NO_SCENARIO_TABLE_NAMES),
        }
        _assert(
            sorted(rebuild_diff.get("added_after", [])) == sorted(NO_SCENARIO_TABLE_NAMES),
            "重建后应补回 11 张新表",
            failures,
        )
        _assert(
            not {k: v for k, v in rebuild_diff.items() if k != "added_after"},
            f"重建改动了既有表: {rebuild_diff}",
            failures,
        )
        _assert(report["rebuild"]["new_tables_empty"], "重建后新表应为空", failures)

        gate_final = evaluate_run_gate(copy_db, PROJECT_ID, SCENARIO_ID)
        report["gate_after_rebuild"] = {
            "reason_code": gate_final.reason_code,
            "status_code": gate_final.status_code,
            "error_count": gate_final.error_count,
            "issues_from_new_tables": [
                i for i in gate_final.report["issues"] if i["table"] in NO_SCENARIO_TABLE_NAMES
            ],
        }

    src_after = _file_fingerprint(SRC_DB)
    report["source_fingerprint_after"] = src_after
    report["source_untouched"] = src_before == src_after
    _assert(src_before == src_after, "原件被改动（应只在临时副本上操作）", failures)

    report["failures"] = failures
    report["passed"] = not failures

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    json_path = EVIDENCE_DIR / "q8a-no-tables-three-way.json"
    md_path = EVIDENCE_DIR / "q8a-no-tables-three-way.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = [
        "# 2.5a Q8-A 真实旧库副本三向验证报告",
        "",
        f"- 生成时间（UTC）：{report['generated_at']}",
        f"- 原件：`{report['source_db']}`（sha256 `{src_before['sha256'][:16]}…`，{src_before['size_bytes']} 字节）",
        f"- 原件未被改动：**{'是' if report['source_untouched'] else '否'}**（副本上执行全部操作）",
        f"- 情景：`{PROJECT_ID}` / `{SCENARIO_ID}`；哈希口径版本：`{HASH_VERSION}`",
        f"- 结论：**{'通过' if report['passed'] else '未通过'}**",
        "",
        "## ① 升级（只增 11 张新表）",
        "",
        f"- 基线表数 {report['baseline_table_count']} → 升级后 {report['upgrade']['table_count_after']}",
        f"- 新增表（{len(report['upgrade']['added_tables'])}）：{', '.join(report['upgrade']['added_tables'])}",
        f"- 既有表差异：{report['upgrade']['existing_table_diff'] or '无（DDL / 列 / 行数 / 内容摘要全等）'}",
        f"- 新表列清单 = `id + scenario_pk + 规范字段模型字段`：{'全部一致' if not failures else '见失败项'}",
        "",
        "## 情景级读写往返与哈希覆盖",
        "",
        f"- `site_facility_options` 写入 {report['round_trip']['site_facility_options']['row_count']} 行、"
        f"`no_business_rules` 写入 {report['round_trip']['no_business_rules']['row_count']} 行，均读回一致",
        f"- 写入新表后输入快照哈希变化：**{'是' if report['round_trip']['hash_changed_by_new_table_write'] else '否'}**"
        f"（`{h0[:12]}…` → `{h1[:12]}…`）",
        f"- 清空新表后哈希回到写入前：**{'是' if report['round_trip']['hash_restored_after_clear'] else '否'}**",
        f"- 门禁（新表有行时）：`{report['gate_with_rows']['reason_code']}` / {report['gate_with_rows']['status_code']}，"
        f"来自新表的问题 {len(report['gate_with_rows']['issues_from_new_tables'])} 条",
        "",
        "## ② 回滚（DROP 11 张新表）",
        "",
        f"- 与升级前基线对比：{report['rollback']['diff_vs_baseline'] or '无差异（逐表 DDL / 行数 / 内容摘要全等）'}",
        f"- 表数：{report['rollback']['table_count']}；既有读取链路可用：是",
        "",
        "## ③ 重建（再次升级，幂等）",
        "",
        f"- 补回新表（{len(report['rebuild']['added_tables'])}）：{', '.join(report['rebuild']['added_tables'])}",
        f"- 既有表差异：{report['rebuild']['existing_table_diff'] or '无'}",
        f"- 新表为空：{'是' if report['rebuild']['new_tables_empty'] else '否'}",
        f"- 门禁（重建后）：`{report['gate_after_rebuild']['reason_code']}` / "
        f"{report['gate_after_rebuild']['status_code']}，ERROR {report['gate_after_rebuild']['error_count']} 条，"
        f"来自新表的问题 {len(report['gate_after_rebuild']['issues_from_new_tables'])} 条",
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
