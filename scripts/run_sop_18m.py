"""Anylo 18 个月月度 S&OP 命令行工具（模式 B 秒算比选 + 模式 A ALX NO/GFA 导出）。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.erp import (
    FileErpDropConnector,
    SqlErpReadOnlyConnector,
    export_sop_plan_for_erp_review,
    run_erp_circuit_breaker,
    sync_bundle_to_gate_snapshot_dict,
)
from engine.exporters import export_sop_to_alx_gfa_excel, export_sop_to_alx_no_excel
from engine.parsers import parse_alx_no_results, reconcile_sop_mode_a_vs_b
from engine.scenario_loader import load_case_scenario
from engine.sop import (
    MonthlyActualRecord,
    PreviousPlanBaseline,
    SopRunConfig,
    apply_monthly_snapshot_to_sop,
    build_sop_data_package,
    evaluate_plan_vs_actual,
    run_representative_week_calibration,
)
from engine.sop.no_adapter import (
    compare_sop_strategies_via_no,
    solve_sop_plan_via_no,
)


def _cmd_plan(args: argparse.Namespace) -> None:
    bundle = load_case_scenario(Path(args.case), args.scenario)
    pkg = build_sop_data_package(
        bundle,
        horizon_months=args.months,
        demand_version=args.demand_version,
    )
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.strategy == "compare":
        cmp_df, results = compare_sop_strategies_via_no(
            bundle=bundle,
            horizon_months=args.months,
            granularity=args.granularity,
            demand_version=args.demand_version,
            sop_package=pkg,
        )
        cmp_df.to_csv(out_dir / "sop_strategy_comparison.csv", index=False)
        for st_name, res in results.items():
            sub_dir = out_dir / st_name
            sub_dir.mkdir(parents=True, exist_ok=True)
            res.production_load_df.to_csv(sub_dir / "production_load.csv", index=False)
            res.warehouse_load_df.to_csv(sub_dir / "warehouse_load.csv", index=False)
            res.transport_load_df.to_csv(sub_dir / "transport_load.csv", index=False)
            res.monthly_pnl_df.to_csv(sub_dir / "monthly_pnl.csv", index=False)
        print(
            json.dumps(
                {
                    "mode": "compare",
                    "case_id": bundle.manifest.case_id,
                    "scenario_id": bundle.scenario_id,
                    "granularity": args.granularity,
                    "demand_version": args.demand_version,
                    "strategies": cmp_df.to_dict("records"),
                    "output_dir": str(out_dir),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        res = solve_sop_plan_via_no(
            bundle=bundle,
            config=SopRunConfig(
                horizon_months=args.months,
                granularity=args.granularity,
                demand_version=args.demand_version,
                strategy=args.strategy,
            ),
            sop_package=pkg,
        )
        res.production_load_df.to_csv(out_dir / "production_load.csv", index=False)
        res.warehouse_load_df.to_csv(out_dir / "warehouse_load.csv", index=False)
        res.transport_load_df.to_csv(out_dir / "transport_load.csv", index=False)
        res.monthly_pnl_df.to_csv(out_dir / "monthly_pnl.csv", index=False)
        (out_dir / "summary.json").write_text(
            json.dumps({"summary": res.summary, "cost_breakdown_cny": res.cost_breakdown_cny}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(json.dumps({"summary": res.summary, "cost_breakdown_cny": res.cost_breakdown_cny}, ensure_ascii=False, indent=2))


def _cmd_export_no(args: argparse.Namespace) -> None:
    bundle = load_case_scenario(Path(args.case), args.scenario)
    out = export_sop_to_alx_no_excel(
        bundle=bundle,
        out_path=Path(args.out),
        horizon_months=args.months,
        demand_version=args.demand_version,
    )
    print(f"已导出 60 表 ALX NO S&OP 工作簿: {out}")


def _cmd_export_gfa(args: argparse.Namespace) -> None:
    bundle = load_case_scenario(Path(args.case), args.scenario)
    out = export_sop_to_alx_gfa_excel(
        bundle=bundle,
        out_path=Path(args.out),
        horizon_months=args.months,
        demand_version=args.demand_version,
        include_existing_dcs=not args.greenfield_only,
    )
    print(f"已导出 33 表 ALX GFA 选址工作簿: {out}")


def _cmd_reconcile_no(args: argparse.Namespace) -> None:
    bundle = load_case_scenario(Path(args.case), args.scenario)
    mode_a = parse_alx_no_results(Path(args.no_path), bundle=bundle, iteration=args.iteration)
    pkg = build_sop_data_package(bundle, horizon_months=args.months, demand_version=args.demand_version)
    mode_b = solve_sop_plan_via_no(
        bundle,
        config=SopRunConfig(
            horizon_months=args.months,
            demand_version=args.demand_version,
            strategy=args.strategy,
        ),
        sop_package=pkg,
    )
    report = reconcile_sop_mode_a_vs_b(mode_a, mode_b)
    if args.out:
        out_fp = Path(args.out)
        out_fp.parent.mkdir(parents=True, exist_ok=True)
        out_fp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"headline_diffs": report["headline_diffs"], "cost_comparison": report["cost_comparison"]}, ensure_ascii=False, indent=2))


def _cmd_calibrate(args: argparse.Namespace) -> None:
    bundle = load_case_scenario(Path(args.case), args.scenario)
    cal = run_representative_week_calibration(
        bundle=bundle,
        target_month_id=args.month,
        demand_version=args.demand_version,
        horizon_months=args.months,
    )
    payload = {
        "target_month_id": cal["target_month_id"],
        "shopfloor_calibration": cal["shopfloor_calibration"],
        "lastmile_calibration": cal["lastmile_calibration"],
        "sop_impact": cal["sop_impact"],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _cmd_erp_sync(args: argparse.Namespace) -> None:
    bundle = load_case_scenario(Path(args.case), args.scenario)
    if args.erp_sqlite:
        conn = SqlErpReadOnlyConnector(f"sqlite:///{Path(args.erp_sqlite).as_posix()}")
    elif args.erp_dir:
        conn = FileErpDropConnector(Path(args.erp_dir))
    else:
        raise SystemExit("必须提供 --erp-sqlite 或 --erp-dir")

    sync_bundle = conn.pull_sync_bundle()
    pkg = build_sop_data_package(bundle, horizon_months=args.months, demand_version=args.demand_version)
    gate_snap = sync_bundle_to_gate_snapshot_dict(sync_bundle)
    report = run_erp_circuit_breaker(
        bundle=bundle,
        snapshot=gate_snap,
        firm_work_orders=sync_bundle.firm_work_orders,
        sop_package=pkg,
    )
    out: dict = {"circuit_breaker": report.to_dict(), "source": sync_bundle.source_desc}
    if report.passed and args.run_plan:
        roll_bundle = bundle
        roll_pkg = pkg
        if sync_bundle.snapshot is not None:
            roll_bundle, roll_pkg, snap_meta = apply_monthly_snapshot_to_sop(
                bundle,
                sync_bundle.snapshot,
                horizon_months=args.months,
                demand_version=args.demand_version,
                sop_package=pkg,
            )
            out["snapshot_meta"] = snap_meta
        prev_base = (
            PreviousPlanBaseline.model_validate_json(Path(args.prev_baseline).read_text(encoding="utf-8"))
            if args.prev_baseline
            else None
        )
        res = solve_sop_plan_via_no(
            roll_bundle,
            config=SopRunConfig(
                horizon_months=args.months,
                demand_version=args.demand_version,
                strategy=args.strategy,
                frozen_months=args.frozen_months,
                slushy_months=args.slushy_months,
                churn_penalty_cny_per_unit=args.churn_penalty,
                previous_plan_baseline=prev_base,
            ),
            sop_package=roll_pkg,
        )
        out["plan_summary"] = res.summary
        out["stability_metrics"] = res.stability_metrics
        out["diagnostics"] = res.diagnostics
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if not report.passed:
        raise SystemExit(2)


def _cmd_export_erp(args: argparse.Namespace) -> None:
    bundle = load_case_scenario(Path(args.case), args.scenario)
    res = solve_sop_plan_via_no(
        bundle,
        config=SopRunConfig(
            horizon_months=args.months,
            demand_version=args.demand_version,
            strategy=args.strategy,
        ),
    )
    paths = export_sop_plan_for_erp_review(res, Path(args.out_dir))
    print(json.dumps({k: str(v) for k, v in paths.items()}, ensure_ascii=False, indent=2))


def _cmd_plan_vs_actual(args: argparse.Namespace) -> None:
    import pandas as pd

    bundle = load_case_scenario(Path(args.case), args.scenario)
    res = solve_sop_plan_via_no(
        bundle,
        config=SopRunConfig(
            horizon_months=args.months,
            demand_version=args.demand_version,
            strategy=args.strategy,
        ),
    )
    ap = Path(args.actuals)
    if ap.suffix.lower() == ".json":
        raw_list = json.loads(ap.read_text(encoding="utf-8"))
        actuals = [MonthlyActualRecord.model_validate(item) for item in raw_list]
    else:
        actuals = pd.read_csv(ap)
    report = evaluate_plan_vs_actual(res, actuals)
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="Anylo 18 个月月度 S&OP 双模 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_plan = sub.add_parser("plan", help="运行模式 B (OR-Tools) 18 个月优化或 4 策略对比")
    p_plan.add_argument("--case", default="cases/examples/sandbox_24w")
    p_plan.add_argument("--scenario", default="baseline")
    p_plan.add_argument("--months", type=int, default=18)
    p_plan.add_argument("--granularity", choices=["monthly_18", "hybrid_12w_15m"], default="monthly_18")
    p_plan.add_argument("--demand-version", default="CONSENSUS")
    p_plan.add_argument(
        "--strategy",
        choices=["compare", "baseline_rigid", "prebuild_overflow", "flex_capacity", "mip_optimal"],
        default="compare",
    )
    p_plan.add_argument("--out-dir", default="output/sop/plan_run")

    p_no = sub.add_parser("export-no", help="导出模式 A (ALX 3.4.3 60 表 NO 工作簿)")
    p_no.add_argument("--case", default="cases/examples/sandbox_24w")
    p_no.add_argument("--scenario", default="baseline")
    p_no.add_argument("--months", type=int, default=18)
    p_no.add_argument("--demand-version", default="CONSENSUS")
    p_no.add_argument("--out", default="output/alx/sandbox_24w/inputs/no/sandbox_18m_sop_NO.xlsx")

    p_gfa = sub.add_parser("export-gfa", help="导出模式 A (ALX 3.4.3 33 表 GFA 选址工作簿)")
    p_gfa.add_argument("--case", default="cases/examples/sandbox_24w")
    p_gfa.add_argument("--scenario", default="baseline")
    p_gfa.add_argument("--months", type=int, default=18)
    p_gfa.add_argument("--demand-version", default="CONSENSUS")
    p_gfa.add_argument("--greenfield-only", action="store_true")
    p_gfa.add_argument("--out", default="output/alx/sandbox_24w/inputs/gfa/sandbox_18m_sop_GFA.xlsx")

    p_rec = sub.add_parser("reconcile-no", help="解析 ALX NO 实跑结果并与模式 B OR-Tools 对账")
    p_rec.add_argument("--case", default="cases/examples/sandbox_24w")
    p_rec.add_argument("--scenario", default="baseline")
    p_rec.add_argument("--no-path", default="output/alx/sandbox_24w/outputs/no/consensus_18m")
    p_rec.add_argument("--iteration", type=int, default=1)
    p_rec.add_argument("--months", type=int, default=18)
    p_rec.add_argument("--demand-version", default="CONSENSUS")
    p_rec.add_argument(
        "--strategy",
        choices=["baseline_rigid", "prebuild_overflow", "flex_capacity", "mip_optimal"],
        default="mip_optimal",
    )
    p_rec.add_argument("--out", default=None)

    p_cal = sub.add_parser("calibrate", help="执行代表周车间/末端物理标定并输出 18 月传导影响")
    p_cal.add_argument("--case", default="cases/examples/sandbox_24w")
    p_cal.add_argument("--scenario", default="baseline")
    p_cal.add_argument("--months", type=int, default=18)
    p_cal.add_argument("--demand-version", default="CONSENSUS")
    p_cal.add_argument("--month", default=None)

    p_erp = sub.add_parser("erp-sync", help="从 ERP SQL/文件目录只读抽数、执行脏数据熔断并可选滚算 S&OP")
    p_erp.add_argument("--case", default="cases/examples/sandbox_24w")
    p_erp.add_argument("--scenario", default="baseline")
    p_erp.add_argument("--erp-sqlite", default=None)
    p_erp.add_argument("--erp-dir", default=None)
    p_erp.add_argument("--months", type=int, default=18)
    p_erp.add_argument("--demand-version", default="CONSENSUS")
    p_erp.add_argument("--strategy", default="mip_optimal")
    p_erp.add_argument("--frozen-months", type=int, default=1)
    p_erp.add_argument("--slushy-months", type=int, default=2)
    p_erp.add_argument("--churn-penalty", type=float, default=25.0)
    p_erp.add_argument("--prev-baseline", default=None)
    p_erp.add_argument("--run-plan", action="store_true")

    p_exp = sub.add_parser("export-erp", help="导出 S&OP 生产/调拨/运力复核 CSV 与 Excel 包")
    p_exp.add_argument("--case", default="cases/examples/sandbox_24w")
    p_exp.add_argument("--scenario", default="baseline")
    p_exp.add_argument("--months", type=int, default=18)
    p_exp.add_argument("--demand-version", default="CONSENSUS")
    p_exp.add_argument("--strategy", default="mip_optimal")
    p_exp.add_argument("--out-dir", default="output/sop/erp_review")

    p_pva = sub.add_parser("plan-vs-actual", help="执行月度 Plan vs Actual 实绩偏差归因与校准建议")
    p_pva.add_argument("--case", default="cases/examples/sandbox_24w")
    p_pva.add_argument("--scenario", default="baseline")
    p_pva.add_argument("--months", type=int, default=18)
    p_pva.add_argument("--demand-version", default="CONSENSUS")
    p_pva.add_argument("--strategy", default="mip_optimal")
    p_pva.add_argument("--actuals", required=True)

    args = parser.parse_args()
    if args.cmd == "plan":
        _cmd_plan(args)
    elif args.cmd == "export-no":
        _cmd_export_no(args)
    elif args.cmd == "export-gfa":
        _cmd_export_gfa(args)
    elif args.cmd == "reconcile-no":
        _cmd_reconcile_no(args)
    elif args.cmd == "calibrate":
        _cmd_calibrate(args)
    elif args.cmd == "erp-sync":
        _cmd_erp_sync(args)
    elif args.cmd == "export-erp":
        _cmd_export_erp(args)
    elif args.cmd == "plan-vs-actual":
        _cmd_plan_vs_actual(args)


if __name__ == "__main__":
    main()
