"""Anylo 快慢双循环编排、蒙特卡洛实验与 ALX 慢校验对账 CLI。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.orchestrator import (  # noqa: E402
    reconcile_fast_vs_alx,
    render_fast_vs_alx_markdown,
    render_monte_carlo_markdown,
    run_fast_loop,
    run_monte_carlo,
)
from engine.parsers.alx_results import parse_alx_results_dir  # noqa: E402
from engine.scenario_loader import load_case_scenario  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="运行 Anylo 三层快循环迭代、蒙特卡洛实验及 ALX 慢校验对账")
    parser.add_argument("--case", type=Path, required=True, help="案例目录（含 case.yaml 与 base/）")
    parser.add_argument("--scenario", type=str, default="baseline", help="场景补丁名称（默认 baseline）")
    parser.add_argument("--max-iters", type=int, default=5, help="内层快循环最大迭代次数")
    parser.add_argument("--seed", type=int, default=42, help="确定性随机种子")
    parser.add_argument("--info-delay-weeks", type=int, default=1, help="信息传递滞后周数")
    parser.add_argument("--monte-carlo", type=int, default=0, help="可选：运行蒙特卡洛复现次数（如 30）")
    parser.add_argument("--demand-cv", type=float, default=0.10, help="蒙特卡洛需求波动变异系数")
    parser.add_argument("--alx-results-dir", type=Path, default=None, help="可选：ALX 3.4.3 实跑输出目录，执行快慢对账")
    parser.add_argument("--project-db", type=Path, default=None, help="可选：写入规范工程库 project.sqlite")
    parser.add_argument("--out-dir", type=Path, default=Path("output/fast_loop"), help="输出报告与 JSON 目录")
    args = parser.parse_args()

    bundle = load_case_scenario(args.case, args.scenario)
    fast_res = run_fast_loop(
        bundle=bundle,
        max_iters=args.max_iters,
        seed=args.seed,
        info_delay_weeks=args.info_delay_weeks,
        project_db=args.project_db,
    )

    args.out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = args.out_dir / f"{bundle.scenario_id}_fast_summary.json"
    summary_payload = {
        "summary": fast_res.summary,
        "cost_breakdown_cny": fast_res.cost_breakdown_cny,
        "iterations": [vars(it) for it in fast_res.iterations],
        "validation_errors": fast_res.validation_errors,
    }
    summary_path.write_text(json.dumps(summary_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[OK] 快循环完成: {fast_res.run_id} | iters={len(fast_res.iterations)} | "
        f"converged={fast_res.converged} | otif={fast_res.summary['otif_ratio']:.4f} | "
        f"contracts={'PASS' if fast_res.validation_passed else 'FAIL'}"
    )
    print(f"     摘要输出: {summary_path}")

    if args.alx_results_dir is not None and args.alx_results_dir.is_dir():
        alx_m = parse_alx_results_dir(args.alx_results_dir, args.alx_results_dir.name)
        recon = reconcile_fast_vs_alx(fast_res, alx_m, bundle)
        recon_md = render_fast_vs_alx_markdown(recon)
        recon_md_path = args.out_dir / f"{bundle.scenario_id}_fast_vs_alx.md"
        recon_json_path = args.out_dir / f"{bundle.scenario_id}_fast_vs_alx.json"
        recon_md_path.write_text(recon_md, encoding="utf-8")
        recon_json_path.write_text(json.dumps(recon, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[OK] 快慢对账报告已写入: {recon_md_path}")

    if args.monte_carlo > 0:
        mc_res = run_monte_carlo(
            bundle=bundle,
            n_replications=args.monte_carlo,
            base_seed=args.seed,
            demand_cv=args.demand_cv,
            info_delay_weeks=args.info_delay_weeks,
        )
        mc_md = render_monte_carlo_markdown(mc_res)
        mc_md_path = args.out_dir / f"{bundle.scenario_id}_monte_carlo.md"
        mc_json_path = args.out_dir / f"{bundle.scenario_id}_monte_carlo.json"
        mc_md_path.write_text(mc_md, encoding="utf-8")
        mc_json_path.write_text(
            json.dumps(
                {
                    "scenario_id": mc_res.scenario_id,
                    "n_replications": mc_res.n_replications,
                    "base_seed": mc_res.base_seed,
                    "demand_cv": mc_res.demand_cv,
                    "converged_count": mc_res.converged_count,
                    "metrics_stats": mc_res.metrics_stats,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(
            f"[OK] 蒙特卡洛 {mc_res.n_replications} 次完成 | "
            f"OTIF P50={mc_res.metrics_stats['otif_ratio']['p50']:.4f} "
            f"P90={mc_res.metrics_stats['otif_ratio']['p90']:.4f} | 报告: {mc_md_path}"
        )

    return 0 if fast_res.validation_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
