"""Simio L2 车间交换与联调 CLI（导出输入包 / 回收输出 / MCP 直连运行 / L1-L2 交叉比对）。"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Literal

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.adapters import (  # noqa: E402
    SIMIO_CONTRACT_VERSION,
    PythonShopfloorAdapter,
    SimioMcpTransport,
    SimioShopfloorAdapter,
    compare_l1_l2_feedback,
)
from engine.scenario_loader import load_case_scenario  # noqa: E402
from engine.solvers import solve_interplant_fast  # noqa: E402
from engine.storage import save_shopfloor_run_to_db  # noqa: E402


def _cmd_export(args: argparse.Namespace) -> int:
    bundle = load_case_scenario(Path(args.case_dir), args.scenario)
    run_id = args.run_id or f"SIMIO_{args.scenario}_{uuid.uuid4().hex[:8]}"
    fast_res = solve_interplant_fast(bundle=bundle, run_id=run_id, seed=args.seed)
    adapter = SimioShopfloorAdapter(exchange_root=Path(args.exchange_root))
    fmt: Literal["csv", "json"] = "json" if args.fmt == "json" else "csv"
    package, run_dir = adapter.export_for_simio(
        bundle=bundle,
        orders=fast_res.plant_orders_df,
        exchange_root=Path(args.exchange_root),
        run_id=run_id,
        mode=args.mode,
        routing_mode=args.routing_mode,
        file_format=fmt,
    )
    fast_res.plant_orders_df.to_csv(run_dir / "plant_production_orders.csv", index=False, encoding="utf-8-sig")
    print(
        json.dumps(
            {
                "status": "EXPORTED",
                "run_id": package.run_id,
                "run_dir": str(run_dir),
                "in_dir": str(run_dir / "in"),
                "out_dir": str(run_dir / "out"),
                "manifest": package.to_manifest(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _load_orders_for_collect(bundle_case_dir: Path, scenario: str, run_dir: Path, run_id: str, seed: int):
    import pandas as pd

    csv_path = run_dir / "plant_production_orders.csv"
    if csv_path.is_file():
        return pd.read_csv(csv_path)
    json_path = run_dir / "plant_production_orders.json"
    if json_path.is_file():
        return pd.read_json(json_path)
    bundle = load_case_scenario(bundle_case_dir, scenario)
    return solve_interplant_fast(bundle=bundle, run_id=run_id, seed=seed).plant_orders_df


def _cmd_collect(args: argparse.Namespace) -> int:
    bundle = load_case_scenario(Path(args.case_dir), args.scenario)
    run_dir = Path(args.run_dir)
    run_id = args.run_id or run_dir.name
    orders_df = _load_orders_for_collect(Path(args.case_dir), args.scenario, run_dir, run_id, args.seed)

    adapter = SimioShopfloorAdapter()
    wo_df, cap_df, raw_res = adapter.collect_simio_feedback(
        bundle=bundle,
        orders=orders_df,
        run_dir=run_dir,
        mode=args.mode,
        routing_mode=args.routing_mode,
    )
    wo_df.to_csv(run_dir / "shopfloor_wo_feedback.csv", index=False, encoding="utf-8-sig")
    cap_df.to_csv(run_dir / "shopfloor_capacity_feedback.csv", index=False, encoding="utf-8-sig")
    if args.project_db:
        save_shopfloor_run_to_db(
            db_url_or_path=Path(args.project_db),
            project_id=bundle.manifest.case_id,
            scenario_id=bundle.scenario_id,
            run_id=run_id,
            orders_df=orders_df,
            wo_feedback_df=wo_df,
            capacity_feedback_df=cap_df,
            backend="L2_SIMIO",
            source_dir=str(run_dir),
            seed=args.seed,
        )
    print(
        json.dumps(
            {
                "status": "COLLECTED",
                "run_id": run_id,
                "wo_rows": len(wo_df),
                "capacity_rows": len(cap_df),
                "logs_found": sorted(raw_res.logs.keys()),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_run_mcp(args: argparse.Namespace) -> int:
    bundle = load_case_scenario(Path(args.case_dir), args.scenario)
    run_id = args.run_id or f"SIMIO_MCP_{args.scenario}_{uuid.uuid4().hex[:8]}"
    fast_res = solve_interplant_fast(bundle=bundle, run_id=run_id, seed=args.seed)
    orders_df = fast_res.plant_orders_df

    transport = SimioMcpTransport(
        endpoint_url=args.endpoint,
        expected_contract_version=args.contract_version,
        expected_model_name=args.expected_model,
    )
    adapter = SimioShopfloorAdapter(
        transport=transport,
        default_mode=args.mode,
        default_routing_mode=args.routing_mode,
    )
    wo_df, cap_df = adapter.run_schedule(orders_df, {"bundle": bundle, "run_id": run_id})
    if args.project_db:
        save_shopfloor_run_to_db(
            db_url_or_path=Path(args.project_db),
            project_id=bundle.manifest.case_id,
            scenario_id=bundle.scenario_id,
            run_id=run_id,
            orders_df=orders_df,
            wo_feedback_df=wo_df,
            capacity_feedback_df=cap_df,
            backend="L2_SIMIO",
            source_dir=args.endpoint,
            seed=args.seed,
        )
    print(
        json.dumps(
            {
                "status": "COMPLETED_MCP",
                "run_id": run_id,
                "wo_rows": len(wo_df),
                "capacity_rows": len(cap_df),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_compare_l1_l2(args: argparse.Namespace) -> int:
    bundle = load_case_scenario(Path(args.case_dir), args.scenario)
    run_dir = Path(args.run_dir)
    run_id = args.run_id or run_dir.name
    orders_df = _load_orders_for_collect(Path(args.case_dir), args.scenario, run_dir, run_id, args.seed)

    l1_wo, l1_cap = PythonShopfloorAdapter().run_schedule(
        orders_df,
        {"bundle": bundle, "run_id": f"{run_id}_L1", "seed": args.seed},
    )
    l2_wo, l2_cap, _ = SimioShopfloorAdapter().collect_simio_feedback(
        bundle=bundle,
        orders=orders_df,
        run_dir=run_dir,
        mode=args.mode,
        routing_mode=args.routing_mode,
    )
    report = compare_l1_l2_feedback(l1_wo, l1_cap, l2_wo, l2_cap)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Anylo Simio L2 车间交换与联调工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_exp = sub.add_parser("export", help="导出标准 Simio ISA-95 输入包")
    p_exp.add_argument("--case-dir", required=True)
    p_exp.add_argument("--scenario", default="baseline")
    p_exp.add_argument("--exchange-root", default=str(ROOT_DIR / "output" / "simio_exchange"))
    p_exp.add_argument("--run-id", default=None)
    p_exp.add_argument("--mode", choices=["plan", "sim", "experiment"], default="plan")
    p_exp.add_argument("--routing-mode", choices=["product", "order"], default="product")
    p_exp.add_argument("--fmt", choices=["csv", "json"], default="csv")
    p_exp.add_argument("--seed", type=int, default=42)
    p_exp.set_defaults(func=_cmd_export)

    p_col = sub.add_parser("collect", help="从 Simio 输出目录回收反馈并校验")
    p_col.add_argument("--case-dir", required=True)
    p_col.add_argument("--scenario", default="baseline")
    p_col.add_argument("--run-dir", required=True)
    p_col.add_argument("--run-id", default=None)
    p_col.add_argument("--mode", choices=["plan", "sim", "experiment"], default=None)
    p_col.add_argument("--routing-mode", choices=["product", "order"], default=None)
    p_col.add_argument("--project-db", default=None)
    p_col.add_argument("--seed", type=int, default=42)
    p_col.set_defaults(func=_cmd_collect)

    p_mcp = sub.add_parser("run-mcp", help="通过本机 Simio Interactive MCP 执行全自动闭环")
    p_mcp.add_argument("--case-dir", required=True)
    p_mcp.add_argument("--scenario", default="baseline")
    p_mcp.add_argument("--endpoint", default="http://localhost:51310/")
    p_mcp.add_argument("--contract-version", default=SIMIO_CONTRACT_VERSION)
    p_mcp.add_argument("--expected-model", default=None)
    p_mcp.add_argument("--run-id", default=None)
    p_mcp.add_argument("--mode", choices=["plan", "sim", "experiment"], default="plan")
    p_mcp.add_argument("--routing-mode", choices=["product", "order"], default="product")
    p_mcp.add_argument("--project-db", default=None)
    p_mcp.add_argument("--seed", type=int, default=42)
    p_mcp.set_defaults(func=_cmd_run_mcp)

    p_cmp = sub.add_parser("compare-l1-l2", help="对比同一批次工单下 L1 Python 与 L2 Simio 反馈差异")
    p_cmp.add_argument("--case-dir", required=True)
    p_cmp.add_argument("--scenario", default="baseline")
    p_cmp.add_argument("--run-dir", required=True)
    p_cmp.add_argument("--run-id", default=None)
    p_cmp.add_argument("--mode", choices=["plan", "sim", "experiment"], default=None)
    p_cmp.add_argument("--routing-mode", choices=["product", "order"], default=None)
    p_cmp.add_argument("--seed", type=int, default=42)
    p_cmp.set_defaults(func=_cmd_compare_l1_l2)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
