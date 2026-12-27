"""核验隔离环境导出的高管决策简报（HTML）与 7-sheet 核对包（xlsx）。

用法（Python 3.12，仓库根 C:\\AI\\Anylo）：
    python docs/evidence/phase4/audit-remediation-v1/check_exported_brief.py

只读打开导出产物，不写任何文件（结果由调用方重定向到 exported-brief-check.log）。
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

BASE = Path(r"C:\Temp\anylo_audit_v1\exports\briefs")

TOKENS = [
    "unit_value",
    "working_capital",
    "wacc_annual_rate",
    "solve_status",
    "JOB_",
    "OPTIMAL",
    "ValueError",
    "stockout_penalty",
]

MUST_HAVE = {
    "p0_2_missing_caliber_text": "缺少毛利口径，无法计算",
    "p1_1_incomplete_status": "口径不全，待补证",
    "p1_1_progress": "1/4 项已判定，3 项待补口径",
}

MUST_NOT_HAVE = {
    "p0_2_no_yen_zero_total": "可加项合计：¥0",
    "p1_1_no_maintain_plan": "维持当前方案",
    "p1_1_no_all_达标": "各项口径均达标",
}


def latest_pair() -> tuple[Path, Path]:
    htmls = sorted(BASE.glob("executive_brief_*.html"), key=lambda p: p.stat().st_mtime)
    xlsxs = sorted(BASE.glob("executive_brief_*.xlsx"), key=lambda p: p.stat().st_mtime)
    if not htmls or not xlsxs:
        raise SystemExit("未找到导出产物")
    return htmls[-1], xlsxs[-1]


def xlsx_plain_text(path: Path) -> tuple[str, int]:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        sheets = [n for n in names if n.startswith("xl/worksheets/sheet")]
        blob = ""
        for name in names:
            if name.startswith("xl/worksheets/") or name == "xl/sharedStrings.xml":
                blob += zf.read(name).decode("utf-8")
    plain = re.sub(r"<[^>]+>", " ", blob)
    plain = re.sub(r"\s+", " ", plain)
    return plain, len(sheets)


def report(label: str, text: str, sheet_count: int | None = None) -> None:
    print(f"=== {label} ===")
    if sheet_count is not None:
        print(f"  sheets={sheet_count}")
    for key, needle in MUST_HAVE.items():
        print(f"  {key}={needle in text}")
    for key, needle in MUST_NOT_HAVE.items():
        print(f"  {key}={needle not in text}")
    print("  tech_hits=", {t: text.count(t) for t in TOKENS if t in text})


def main() -> None:
    html_path, xlsx_path = latest_pair()
    print(f"HTML={html_path.name} XLSX={xlsx_path.name}")
    html = html_path.read_text(encoding="utf-8")
    report("HTML 简报", html)
    plain, sheets = xlsx_plain_text(xlsx_path)
    report("XLSX 核对包", plain, sheets)

    print()
    print("=== 技术词上下文（HTML，仅首个命中）===")
    for token in TOKENS:
        match = re.search(re.escape(token), html)
        if not match:
            continue
        start = max(0, match.start() - 160)
        end = min(len(html), match.end() + 120)
        context = re.sub(r"\s+", " ", html[start:end])
        print(f"[{token}] ...{context}...")


if __name__ == "__main__":
    main()
