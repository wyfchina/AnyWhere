"""跨层边界契约一键校验 CLI 脚本，并将报告输出至 ``output/contract_validation_report.md``。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.contracts import validate_canonical_dataset  # noqa: E402


def _format_markdown_report(report) -> str:
    status_text = "通过（PASS）" if report.passed else "失败（FAIL）"
    lines = [
        "# Anylo 跨层边界契约校验报告",
        "",
        f"- **综合结论**：{status_text}",
        "",
        "## 一、分项校验结果",
        "",
        "| 校验项 | 状态 | 摘要说明 |",
        "| :--- | :---: | :--- |",
    ]
    for chk in report.checks:
        flag = "PASS" if chk.passed else "FAIL"
        lines.append(f"| {chk.name} | {flag} | {chk.detail} |")

    if report.metrics:
        m = report.metrics
        seg = m["avg_segment_share_pct"]
        lines.extend(
            [
                "",
                "## 二、沙盘基线统计指标",
                "",
                "| 指标 | 实测数值 |",
                "| :--- | :--- |",
                f"| 总订单数（`trace_id` 闭环） | {m['total_orders']} |",
                f"| 节点总数（供应商/工厂/DC/客户） | {m['sites_count']}（{m['suppliers_count']}/{m['factories_count']}/{m['dcs_count']}/{m['customers_count']}） |",
                f"| 物料总数（成品/原材料） | {m['products_count']}（{m['finished_goods_count']}/{m['raw_materials_count']}） |",
                f"| 有效产能折减系数区间（`effective_cap_ratio`） | {m['effective_cap_ratio_min']} ~ {m['effective_cap_ratio_max']} |",
                f"| 延误原因分布 | `{m['delay_reason_counts']}` |",
                f"| 缺货等待流转单数（`stockout_flag=True`） | {m['stockout_count']} |",
                f"| 错班次放大单数（`missed_cutoff_flag=True`） | {m['missed_cutoff_count']} |",
                f"| 末端迟交订单数（`late_minutes>0`） | {m['late_delivery_count']} |",
                f"| 平均全链路交期（小时） | {m['avg_lead_time_hours']} h |",
                f"| 四段耗时平均占比（车间 / 厂际 / DC月台 / 末端） | "
                f"{seg['shopfloor']}% / {seg['interplant']}% / {seg['dc_and_gate']}% / {seg['lastmile']}% |",
            ]
        )

    if report.errors:
        lines.extend(["", "## 三、错误明细", ""])
        for err in report.errors:
            lines.append(f"- {err}")

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="校验 Anylo canonical 与 raw 数据契约")
    parser.add_argument("--canonical-dir", type=Path, default=Path("data/canonical"))
    parser.add_argument("--raw-dir", type=Path, default=Path("data/raw"))
    parser.add_argument(
        "--report-out",
        type=Path,
        default=Path("output/contract_validation_report.md"),
    )
    args = parser.parse_args()

    report = validate_canonical_dataset(args.canonical_dir, args.raw_dir)
    md = _format_markdown_report(report)
    args.report_out.parent.mkdir(parents=True, exist_ok=True)
    args.report_out.write_text(md, encoding="utf-8")

    for chk in report.checks:
        print(f"[{'PASS' if chk.passed else 'FAIL'}] {chk.name}: {chk.detail}")
    if report.metrics:
        print("METRICS:", report.metrics)
    if report.errors:
        print("ERRORS:")
        for err in report.errors:
            print(" -", err)
    print(f"报告已写入: {args.report_out}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
