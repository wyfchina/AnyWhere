"""ETL 数据质量体检报告生成与隔离明细审计输出。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd


@dataclass
class TableAuditSummary:
    """单表清洗前后质量摘要。"""

    table_name: str
    input_rows: int
    valid_rows: int
    repaired_rows: int
    flagged_rows: int
    quarantined_rows: int
    converted_rows: int
    missing_rates: dict[str, float] = field(default_factory=dict)
    issue_counts: dict[str, int] = field(default_factory=dict)
    sample_issues: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class EtlAuditReport:
    """跨表 ETL 数据质量体检总表。"""

    case_id: str
    total_input_rows: int
    total_valid_rows: int
    total_repaired_rows: int
    total_flagged_rows: int
    total_quarantined_rows: int
    total_converted_rows: int
    tables: list[TableAuditSummary] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "total_input_rows": self.total_input_rows,
            "total_valid_rows": self.total_valid_rows,
            "total_repaired_rows": self.total_repaired_rows,
            "total_flagged_rows": self.total_flagged_rows,
            "total_quarantined_rows": self.total_quarantined_rows,
            "total_converted_rows": self.total_converted_rows,
            "tables": [
                {
                    "table_name": t.table_name,
                    "input_rows": t.input_rows,
                    "valid_rows": t.valid_rows,
                    "repaired_rows": t.repaired_rows,
                    "flagged_rows": t.flagged_rows,
                    "quarantined_rows": t.quarantined_rows,
                    "converted_rows": t.converted_rows,
                    "missing_rates": t.missing_rates,
                    "issue_counts": t.issue_counts,
                    "sample_issues": t.sample_issues,
                }
                for t in self.tables
            ],
        }


def render_etl_report_markdown(audit: EtlAuditReport) -> str:
    """渲染数据质量体检报告（先给结论导读，再给分表指标与问题行定位）。"""
    pass_rate = (
        round((audit.total_valid_rows / max(1, audit.total_input_rows)) * 100.0, 2)
        if audit.total_input_rows > 0
        else 100.0
    )
    lines = [
        f"# ETL 数据质量体检报告（`{audit.case_id}`）",
        "",
        f"> **导读**：本次共接入 **{audit.total_input_rows}** 行原始记录，通过 **{audit.total_valid_rows}** 行（通过率 {pass_rate:.2f}%），"
        f"自动修复 **{audit.total_repaired_rows}** 行、完成单位/币种折算 **{audit.total_converted_rows}** 行、"
        f"打标告警 **{audit.total_flagged_rows}** 行、隔离审查 **{audit.total_quarantined_rows}** 行（零静默丢弃）。",
        "",
        "## 一、分表质量矩阵",
        "",
        "| 目标表 | 原始行数 | 有效行数 | 自动修复 | 单位/币种换算 | 标警保留 | 隔离待核 | 异常编码统计 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for t in audit.tables:
        issues_str = ", ".join(f"`{k}`:{v}" for k, v in sorted(t.issue_counts.items())) or "—"
        lines.append(
            f"| `{t.table_name}` | {t.input_rows} | {t.valid_rows} | {t.repaired_rows} | "
            f"{t.converted_rows} | {t.flagged_rows} | {t.quarantined_rows} | {issues_str} |"
        )

    lines.extend(["", "## 二、缺失率与隔离异常定位抽样", ""])
    has_detail = False
    for t in audit.tables:
        if not t.missing_rates and not t.sample_issues:
            continue
        has_detail = True
        lines.append(f"### `{t.table_name}`")
        if t.missing_rates:
            miss_txt = "、".join(f"`{col}` {rate * 100:.1f}%" for col, rate in sorted(t.missing_rates.items()))
            lines.append(f"- 字段原始缺失率：{miss_txt}")
        if t.sample_issues:
            lines.append("- 典型隔离行定位（完整清单见 `quarantine/` 目录）：")
            for smp in t.sample_issues[:10]:
                lines.append(
                    f"  - 文件 `{smp.get('_source_file', '')}` 第 {smp.get('_source_row_index', '?')} 行 "
                    f"[{smp.get('_issue_code', '')}]：{smp.get('_issue_detail', '')}"
                )
        lines.append("")
    if not has_detail:
        lines.append("- 全部输入表未检出字段缺失或隔离异常。")
    return "\n".join(lines)


def write_etl_artifacts(
    audit: EtlAuditReport,
    quarantined: dict[str, pd.DataFrame],
    report_dir: Path,
) -> dict[str, Path]:
    """写出 Markdown 体检报告、JSON 结构化指标及全部隔离明细 CSV。"""
    report_dir.mkdir(parents=True, exist_ok=True)
    md_path = report_dir / "etl_quality_report.md"
    json_path = report_dir / "etl_quality_report.json"
    md_path.write_text(render_etl_report_markdown(audit), encoding="utf-8")
    json_path.write_text(json.dumps(audit.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    paths: dict[str, Path] = {"markdown": md_path, "json": json_path}
    q_dir = report_dir / "quarantine"
    for tname, qdf in quarantined.items():
        if qdf.empty:
            continue
        q_dir.mkdir(parents=True, exist_ok=True)
        qp = q_dir / f"{tname}.csv"
        qdf.to_csv(qp, index=False, encoding="utf-8-sig")
        paths[f"quarantine_{tname}"] = qp
    return paths
