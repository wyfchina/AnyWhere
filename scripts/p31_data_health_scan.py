"""P3.1 一次性数据体检（只读）。

规则口径全部取自规范字段模型 ``engine/schema_registry.py``（不在本脚本另立阈值）：

1. ``products``：``gt`` 约束字段（重量 / 体积 / 每托件数）必须 ``> gt`` 且非空；
2. ``transport_lanes``：条件规则命中时（如 FTL 零载重）``then_field`` 必须满足阈值；
3. ``sites``：声明 ``validator="iana_timezone"`` 的字段必须是有效 IANA 时区标识。

扫描范围：

- 案例包 CSV：``cases/**/base/{products,transport_lanes_and_rates,sites}.csv``；
- 工程库：``output/project.sqlite``（只读 URI，不触发 ``create_all`` 等任何写入）。

本脚本不修改任何数据。用法::

    python scripts/p31_data_health_scan.py
    python scripts/p31_data_health_scan.py --json docs/evidence/p31/data-health.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import zoneinfo
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import schema_registry as reg  # noqa: E402

CSV_FILES = {
    "sites": "sites.csv",
    "products": "products.csv",
    "transport_lanes": "transport_lanes_and_rates.csv",
}
DB_TABLES = {"sites": "sites", "products": "products", "transport_lanes": "transport_lanes"}


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    try:
        na = pd.isna(value)
    except (TypeError, ValueError):
        return False
    return bool(na) if isinstance(na, bool) else False


def _to_float(value: Any) -> float | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(num) else num


def check_gt_fields(table: str, df: pd.DataFrame, source: str) -> list[dict[str, Any]]:
    """必填且 ``> gt`` 的数值字段。"""
    out: list[dict[str, Any]] = []
    for f in reg.get_table(table).fields:
        if f.gt is None or f.name not in df.columns:
            continue
        for row_index, row in df.iterrows():
            raw = row.get(f.name)
            num = None if _is_empty(raw) else _to_float(raw)
            if num is not None and num > f.gt:
                continue
            out.append(
                {
                    "source": source,
                    "table": table,
                    "row_index": int(row_index) if isinstance(row_index, int) else str(row_index),
                    "key": _row_key(table, row),
                    "field": f.name,
                    "value": None if _is_empty(raw) else str(raw),
                    "rule": f"{f.name} > {f.gt}",
                }
            )
    return out


def check_conditional_rules(table: str, df: pd.DataFrame, source: str) -> list[dict[str, Any]]:
    """条件规则（when_field == when_equals 时 then_field 必须满足阈值）。"""
    out: list[dict[str, Any]] = []
    for cr in reg.get_table(table).conditional_rules:
        if cr.when_field not in df.columns or cr.then_field not in df.columns:
            continue
        for row_index, row in df.iterrows():
            when_val = row.get(cr.when_field)
            if _is_empty(when_val) or str(when_val).strip() != str(cr.when_equals):
                continue
            then_val = row.get(cr.then_field)
            if _is_empty(then_val):
                continue
            if cr.then_in is not None:
                # 4.2-3：取值集合约束（与 engine.validation_service 同一口径）
                if str(then_val) not in {str(item) for item in cr.then_in}:
                    out.append(
                        {
                            "source": source,
                            "table": table,
                            "row_index": int(row_index) if isinstance(row_index, int) else str(row_index),
                            "key": _row_key(table, row),
                            "field": cr.then_field,
                            "value": str(then_val),
                            "rule": f"{cr.when_field}={cr.when_equals} 时 {cr.then_field} ∈ {list(cr.then_in)}",
                        }
                    )
                continue
            num = _to_float(then_val)
            if num is None:
                continue
            violated = (
                (cr.then_gt is not None and num <= cr.then_gt)
                or (cr.then_ge is not None and num < cr.then_ge)
                or (cr.then_le is not None and num > cr.then_le)
                or (cr.then_lt is not None and num >= cr.then_lt)
            )
            if not violated:
                continue
            out.append(
                {
                    "source": source,
                    "table": table,
                    "row_index": int(row_index) if isinstance(row_index, int) else str(row_index),
                    "key": _row_key(table, row),
                    "field": cr.then_field,
                    "value": str(then_val),
                    "rule": f"{cr.when_field}={cr.when_equals} 时 {cr.then_field} > {cr.then_gt}",
                }
            )
    return out


def check_iana_timezone(table: str, df: pd.DataFrame, source: str, tz_ok: frozenset[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in reg.get_table(table).fields:
        if f.validator != "iana_timezone" or f.name not in df.columns:
            continue
        for row_index, row in df.iterrows():
            raw = row.get(f.name)
            text = "" if _is_empty(raw) else str(raw).strip()
            if text in tz_ok:
                continue
            out.append(
                {
                    "source": source,
                    "table": table,
                    "row_index": int(row_index) if isinstance(row_index, int) else str(row_index),
                    "key": _row_key(table, row),
                    "field": f.name,
                    "value": None if _is_empty(raw) else str(raw),
                    "rule": "timezone 必须是有效 IANA 时区标识",
                }
            )
    return out


def _row_key(table: str, row: pd.Series) -> str:
    keys = reg.get_table(table).key_fields
    parts = [f"{k}={row.get(k)}" for k in keys if k in row.index]
    return " ".join(parts) if parts else "-"


def iter_case_sources() -> list[tuple[str, dict[str, pd.DataFrame]]]:
    sources: list[tuple[str, dict[str, pd.DataFrame]]] = []
    for case_yaml in sorted((ROOT / "cases").rglob("case.yaml")):
        base = case_yaml.parent / "base"
        frames: dict[str, pd.DataFrame] = {}
        for table, filename in CSV_FILES.items():
            path = base / filename
            if path.is_file():
                frames[table] = pd.read_csv(path)
        if frames:
            sources.append((case_yaml.parent.relative_to(ROOT).as_posix(), frames))
    return sources


def iter_db_sources(db_path: Path) -> list[tuple[str, dict[str, pd.DataFrame]]]:
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        scenario_labels: dict[Any, str] = {}
        if "scenarios" in tables:
            cols = {r[1] for r in con.execute("PRAGMA table_info(scenarios)")}
            if {"id", "project_id", "scenario_id"} <= cols:
                for sid, pid, name in con.execute("SELECT id, project_id, scenario_id FROM scenarios"):
                    scenario_labels[sid] = f"DB {pid}/{name}"
        sources: list[tuple[str, dict[str, pd.DataFrame]]] = []
        for table, db_table in DB_TABLES.items():
            if db_table not in tables:
                continue
            df = pd.read_sql_query(f"SELECT * FROM {db_table}", con)
            if "scenario_pk" in df.columns:
                for spk, group in df.groupby("scenario_pk", sort=True):
                    label = scenario_labels.get(spk, f"DB scenario_pk={spk}")
                    frames = {table: group.reset_index(drop=True)}
                    sources.append((f"{label} · {table}", frames))
            else:
                sources.append((f"DB {db_table}", {table: df}))
        return sources
    finally:
        con.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="P3.1 一次性数据体检（只读）")
    parser.add_argument("--json", dest="json_path", default=None, help="把结构化结果写入该路径")
    args = parser.parse_args()

    tz_ok = frozenset(zoneinfo.available_timezones())
    sources = iter_case_sources()
    db_path = ROOT / "output" / "project.sqlite"
    db_sources = iter_db_sources(db_path) if db_path.is_file() else []

    findings: list[dict[str, Any]] = []
    scope: list[dict[str, Any]] = []
    for label, frames in sources + db_sources:
        for table, df in frames.items():
            scope.append({"source": label, "table": table, "rows": int(len(df))})
            findings += check_gt_fields(table, df, label)
            findings += check_conditional_rules(table, df, label)
            findings += check_iana_timezone(table, df, label, tz_ok)

    by_rule: dict[str, int] = {}
    for item in findings:
        by_rule[item["rule"]] = by_rule.get(item["rule"], 0) + 1

    result = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "db_path": str(db_path) if db_path.is_file() else None,
        "iana_timezone_count": len(tz_ok),
        "scope": scope,
        "violation_count": len(findings),
        "violations_by_rule": by_rule,
        "violations": findings,
    }

    print(f"扫描来源 {len(sources)} 个案例包 + {len(db_sources)} 个工程库表分组；IANA 时区 {len(tz_ok)} 个")
    for item in scope:
        print(f"  - {item['source']} · {item['table']}: {item['rows']} 行")
    print(f"\n违规合计：{len(findings)}")
    for rule, count in sorted(by_rule.items()):
        print(f"  - {rule}: {count}")
    for item in findings[:50]:
        print(f"  ! {item['source']} {item['table']} 行 {item['row_index']} {item['key']} {item['field']}={item['value']}")
    if len(findings) > 50:
        print(f"  ... 其余 {len(findings) - 50} 条见 JSON")

    if args.json_path:
        out_path = Path(args.json_path)
        if not out_path.is_absolute():
            out_path = ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
