"""P3.3 Q8-A：真实旧库副本的「升级 / 回滚 / 重建」三向验证。

只读源库 ``C:\\AI\\Anylo\\output\\project.sqlite``，全部操作在临时副本上执行。
用法::

    python docs/evidence/phase1/verify_q8a_real_db.py <临时副本路径> <证据 md 输出路径>
"""

from __future__ import annotations

import hashlib
import json
import platform
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(r"C:\AI\Anylo")
sys.path.insert(0, str(ROOT))

from engine.storage.repository import (  # noqa: E402
    get_scenario_confirmation,
    init_project_db,
    load_bundle_from_db,
    save_scenario_confirmation,
)

SRC = ROOT / "output" / "project.sqlite"
NEW_TABLE = "scenario_confirmations"

checks: list[dict] = []


def check(name: str, ok: bool, detail=None) -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS" if ok else "FAIL"), "|", name, "|", json.dumps(detail, ensure_ascii=False)[:300] if detail else "")


def snapshot(db: Path):
    con = sqlite3.connect(db)
    try:
        ddl = {
            r[0]: (r[1] or "")
            for r in con.execute("select name, sql from sqlite_master where type='table' order by name")
        }
        counts: dict[str, object] = {}
        cols: dict[str, list[str]] = {}
        for t in ddl:
            try:
                counts[t] = con.execute(f'select count(*) from "{t}"').fetchone()[0]
            except Exception as exc:  # pragma: no cover - 仅用于证据留痕
                counts[t] = f"ERR {exc}"
            cols[t] = [r[1] for r in con.execute(f'pragma table_info("{t}")')]
        return ddl, counts, cols
    finally:
        con.close()


def drop_new(db: Path) -> None:
    con = sqlite3.connect(db)
    try:
        con.execute(f'drop table if exists "{NEW_TABLE}"')
        con.commit()
    finally:
        con.close()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    work = Path(sys.argv[1])
    out = Path(sys.argv[2])
    work.parent.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)

    src_hash_before = file_sha256(SRC)
    src_size = SRC.stat().st_size
    shutil.copy2(SRC, work)

    ddl0, cnt0, cols0 = snapshot(work)
    check(
        "源库副本为升级前状态（无 scenario_confirmations）",
        NEW_TABLE not in ddl0,
        {"tables": len(ddl0), "size_bytes": src_size},
    )

    # ---- 升级：只补新表，不改旧表 ----
    init_project_db(work).dispose()
    ddl1, cnt1, cols1 = snapshot(work)
    added = sorted(set(ddl1) - set(ddl0))
    removed = sorted(set(ddl0) - set(ddl1))
    check("升级只新增 scenario_confirmations 一张表", added == [NEW_TABLE] and removed == [], {"added": added, "removed": removed})
    changed_ddl = [t for t in ddl0 if ddl0[t] != ddl1.get(t)]
    changed_cols = [t for t in cols0 if cols0[t] != cols1.get(t)]
    check("既有表 DDL 与列顺序零改动", not changed_ddl and not changed_cols, {"ddl": changed_ddl, "cols": changed_cols})
    changed_cnt = {t: (cnt0[t], cnt1.get(t)) for t in cnt0 if cnt0[t] != cnt1.get(t)}
    check("既有表行数零变化", not changed_cnt, changed_cnt)

    con = sqlite3.connect(work)
    try:
        pid, sid = con.execute("select project_id, scenario_id from scenarios order by id limit 1").fetchone()
        sites_raw = con.execute(
            "select count(*) from sites where scenario_pk in (select id from scenarios where project_id=? and scenario_id=?)",
            (pid, sid),
        ).fetchone()[0]
    finally:
        con.close()
    check("读取真实旧库情景", bool(pid and sid), {"project_id": pid, "scenario_id": sid, "sites_rows": sites_raw})

    before = get_scenario_confirmation(work, pid, sid)
    check("升级后未确认情景读取返回 None", before is None, before)
    saved = save_scenario_confirmation(work, pid, sid, data_hash="a" * 64, validation_summary={"counts": {"ERROR": 0}})
    after = get_scenario_confirmation(work, pid, sid)
    check("确认记录可写入并读回", after is not None and after["data_hash"] == "a" * 64, {"saved": saved, "after": after})
    saved2 = save_scenario_confirmation(work, pid, sid, data_hash="b" * 64, validation_summary={})
    con = sqlite3.connect(work)
    try:
        rows = con.execute(f'select count(*) from "{NEW_TABLE}"').fetchone()[0]
    finally:
        con.close()
    check("重新确认覆盖同一行（每情景仍为 1 行）", rows == 1 and saved2["data_hash"] == "b" * 64, {"rows": rows})

    bundle = load_bundle_from_db(work, pid, sid)
    check("升级后既有读取链路正常（load_bundle_from_db）", bundle is not None and len(bundle.sites) == sites_raw, {"sites": len(bundle.sites)})

    # ---- 回滚：删新表，旧表读写不受影响 ----
    drop_new(work)
    ddl2, cnt2, cols2 = snapshot(work)
    check("回滚（删除新表）后表集合回到升级前", set(ddl2) == set(ddl0), {"diff": sorted(set(ddl2) ^ set(ddl0))})
    changed_cnt2 = {t: (cnt0[t], cnt2.get(t)) for t in cnt0 if cnt0[t] != cnt2.get(t)}
    check("回滚后既有表行数与列零变化", not changed_cnt2 and all(cols2[t] == cols0[t] for t in cols0), changed_cnt2)

    bundle2 = load_bundle_from_db(work, pid, sid)
    check("回滚后既有读取链路不受影响", bundle2 is not None and len(bundle2.sites) == sites_raw, {"sites": len(bundle2.sites)})

    # ---- 再次升级幂等（任何仓储调用都会幂等补表）----
    ddl3, cnt3, cols3 = snapshot(work)
    check("再次升级幂等（新表回来、旧表不变）", NEW_TABLE in ddl3 and set(ddl3) == set(ddl1), {"diff": sorted(set(ddl3) ^ set(ddl1))})
    changed_cnt3 = {t: (cnt0[t], cnt3.get(t)) for t in cnt0 if cnt0[t] != cnt3.get(t)}
    check("再次升级后既有表行数仍零变化", not changed_cnt3, changed_cnt3)

    # ---- 重建：全新库 ----
    rebuild = work.with_name("rebuild.sqlite")
    if rebuild.exists():
        rebuild.unlink()
    init_project_db(rebuild).dispose()
    ddl4, cnt4, _ = snapshot(rebuild)
    missing_in_rebuild = sorted(set(ddl0) - set(ddl4))
    check("重建库包含新表", NEW_TABLE in ddl4, {"tables": len(ddl4), "missing_vs_old_db": missing_in_rebuild})

    src_hash_after = file_sha256(SRC)
    check("源库文件未被改动（SHA-256 前后一致）", src_hash_before == src_hash_after, {"sha256": src_hash_after})

    passed = sum(1 for c in checks if c["ok"])
    failed = len(checks) - passed
    lines = [
        "# P3.3 Q8-A 真实旧库三向验证证据",
        "",
        f"- 执行时间：{datetime.now().isoformat(timespec='seconds')}",
        f"- 源库：`{SRC}`（{src_size:,} 字节，SHA-256 `{src_hash_after}`，只读）",
        f"- 临时副本：`{work}`（升级 / 回滚 / 再次升级）、`{rebuild}`（重建）",
        f"- 运行环境：Python {platform.python_version()}，仓库 `{ROOT}`",
        f"- 结果：PASS {passed} / FAIL {failed}",
        "",
        "| # | 检查项 | 结果 | 观察值 |",
        "| --- | --- | --- | --- |",
    ]
    for i, c in enumerate(checks, 1):
        detail = json.dumps(c["detail"], ensure_ascii=False) if c["detail"] is not None else ""
        if len(detail) > 220:
            detail = detail[:220] + "…"
        lines.append(f"| {i} | {c['name']} | {'PASS' if c['ok'] else 'FAIL'} | `{detail}` |")
    lines.append("")
    lines.append("说明：回滚一步用原生 SQL 删除新表模拟「升级前」状态；随后调用既有读取链路 `load_bundle_from_db` 时，")
    lines.append("仓储层 `init_project_db` 会幂等补回新表（这正是 Q8-A「只增新表、随时可补」的表现），故再次升级检查通过。")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n=== 汇总：PASS {passed} / FAIL {failed}；证据已写入 {out}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
