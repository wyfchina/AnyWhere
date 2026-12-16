"""通用 anyLogistix 仿真结果自动解析与多场景对比 CLI（轻量 SimAssist 入口）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.parsers.alx_results import (  # noqa: E402
    build_capacity_feedback_from_alx,
    parse_alx_results_dir,
)
from engine.reconcile import compare_scenarios, render_comparison_markdown  # noqa: E402
from engine.storage import save_alx_run_to_db  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="解析并对比一个或多个 anyLogistix 实跑结果目录")
    parser.add_argument(
        "--scenario",
        action="append",
        required=True,
        help="格式：<场景标签>=<导出结果目录>，可多次传入，首个场景作为对比基线",
    )
    parser.add_argument(
        "--report-out",
        type=Path,
        default=Path("output/alx_sim_comparison_report.md"),
        help="Markdown 对比报告输出路径",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=Path("output/alx_sim_comparison.json"),
        help="JSON 对比数据输出路径",
    )
    parser.add_argument(
        "--lines-csv",
        type=Path,
        default=None,
        help="可选：提供产线定义 CSV 以按首个场景反算 shopfloor_capacity_feedback.csv",
    )
    parser.add_argument("--horizon-weeks", type=int, default=24, help="回算产能折减时的周期周数")
    parser.add_argument("--project-db", type=Path, default=None, help="可选：将解析后的实跑 KPI 与时序存入规范工程库")
    parser.add_argument("--project-id", type=str, default="default_project", help="写入规范工程库时的 project_id")
    args = parser.parse_args()

    metrics_list = []
    for item in args.scenario:
        if "=" not in item:
            raise SystemExit(f"--scenario 参数格式必须为 <label>=<dir>，当前收到: {item}")
        label, dir_str = item.split("=", 1)
        metrics_list.append(parse_alx_results_dir(Path(dir_str), label.strip()))

    comparison = compare_scenarios(metrics_list)
    md = render_comparison_markdown(comparison)

    args.report_out.parent.mkdir(parents=True, exist_ok=True)
    args.report_out.write_text(md, encoding="utf-8")

    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(json.dumps(comparison, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.lines_csv is not None and args.lines_csv.is_file():
        import pandas as pd

        lines_df = pd.read_csv(args.lines_csv)
        fb_df = build_capacity_feedback_from_alx(
            metrics_list[0],
            lines_df,
            run_id=f"ALX_{metrics_list[0].scenario_id}",
            horizon_weeks=args.horizon_weeks,
        )
        fb_out = args.report_out.parent / "alx_capacity_feedback.csv"
        fb_df.to_csv(fb_out, index=False, encoding="utf-8-sig")
        print(f"有效产能回流表已写入: {fb_out} ({len(fb_df)} 行)")

    if args.project_db is not None:
        for m in metrics_list:
            rid = save_alx_run_to_db(args.project_db, args.project_id, m.scenario_id, m)
            print(f"实跑结果已入库: {args.project_db} -> project={args.project_id}, run_id={rid}")

    print(f"多场景对比报告已写入: {args.report_out}")
    print(f"多场景结构化 JSON 已写入: {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
