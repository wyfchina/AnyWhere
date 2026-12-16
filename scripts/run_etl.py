"""通用声明式脏数据 ETL 执行 CLI。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.etl import run_etl_pipeline  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="从异构 ERP/MES/WMS 导出文件执行声明式清洗并生成标准案例包")
    parser.add_argument("--config", type=Path, required=True, help="ETL YAML 映射配置文件路径")
    parser.add_argument("--scenario", type=str, default="baseline", help="导出场景名（默认 baseline）")
    parser.add_argument("--out-case", type=Path, default=None, help="输出声明式案例目录（cases/<id>）")
    parser.add_argument("--report-dir", type=Path, default=Path("output/etl_report"), help="体检报告与隔离明细输出目录")
    parser.add_argument("--project-db", type=Path, default=None, help="可选：同步写入规范工程库 project.sqlite（需搭配 --out-case）")
    args = parser.parse_args()

    res = run_etl_pipeline(
        config=args.config,
        scenario_name=args.scenario,
        out_case_dir=args.out_case,
        report_dir=args.report_dir,
        project_db=args.project_db,
    )
    a = res.audit
    print(
        f"[OK] ETL 完成: case={a.case_id} | input={a.total_input_rows} | "
        f"valid={a.total_valid_rows} | repaired={a.total_repaired_rows} | "
        f"converted={a.total_converted_rows} | flagged={a.total_flagged_rows} | "
        f"quarantined={a.total_quarantined_rows}"
    )
    if "markdown" in res.report_paths:
        print(f"     体检报告: {res.report_paths['markdown']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
