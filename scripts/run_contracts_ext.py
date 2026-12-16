"""进阶行业契约扩展 CLI（循环载具/周转箱回流 & 批次保质期 FEFO 推演）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.contracts_ext import (  # noqa: E402
    simulate_batch_fefo,
    simulate_returnable_container_loop,
)


def _cmd_containers(args: argparse.Namespace) -> int:
    in_dir = Path(args.input_dir)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    flows_df = pd.read_csv(in_dir / "interplant_and_dc_flows.csv")
    ctypes_df = pd.read_csv(in_dir / "container_types.csv")
    binds_df = pd.read_csv(in_dir / "container_sku_bindings.csv")
    pools_df = pd.read_csv(in_dir / "container_pool_policies.csv")

    res = simulate_returnable_container_loop(
        flows_df=flows_df,
        container_types_df=ctypes_df,
        sku_bindings_df=binds_df,
        pool_policies_df=pools_df,
        run_id=args.run_id,
        shortage_policy=args.shortage_policy,
        return_delay_multiplier=args.delay_multiplier,
    )
    res.adjusted_flows_df.to_csv(out_dir / "adjusted_flows.csv", index=False, encoding="utf-8-sig")
    res.ledger_df.to_csv(out_dir / "container_ledger.csv", index=False, encoding="utf-8-sig")
    (out_dir / "container_summary.json").write_text(
        json.dumps(res.summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(res.summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_fefo(args: argparse.Namespace) -> int:
    in_dir = Path(args.input_dir)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    lots_df = pd.read_csv(in_dir / "batch_lots.csv")
    demands_df = pd.read_csv(in_dir / "outbound_demands.csv")
    specs_df = pd.read_csv(in_dir / "shelf_life_specs.csv")
    inb_path = in_dir / "inbound_lots.csv"
    inb_df = pd.read_csv(inb_path) if inb_path.is_file() else None

    res = simulate_batch_fefo(
        initial_lots_df=lots_df,
        outbound_demands_df=demands_df,
        shelf_life_specs_df=specs_df,
        inbound_lots_df=inb_df,
        horizon_end=args.horizon_end,
        run_id=args.run_id,
    )
    res.allocations_df.to_csv(out_dir / "fefo_allocations.csv", index=False, encoding="utf-8-sig")
    res.scrap_df.to_csv(out_dir / "expiry_scrap.csv", index=False, encoding="utf-8-sig")
    res.unfulfilled_df.to_csv(out_dir / "unfulfilled_demands.csv", index=False, encoding="utf-8-sig")
    res.ending_lots_df.to_csv(out_dir / "ending_lots.csv", index=False, encoding="utf-8-sig")
    (out_dir / "fefo_summary.json").write_text(
        json.dumps(res.summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(res.summary, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Anylo M5.2 进阶行业契约扩展工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_c = sub.add_parser("containers", help="运行循环载具 / 周转箱回流闭环模拟")
    p_c.add_argument("--input-dir", required=True)
    p_c.add_argument("--output-dir", required=True)
    p_c.add_argument("--run-id", default="RUN_CONT_CLI")
    p_c.add_argument("--shortage-policy", choices=["WAIT_RETURN", "PARTIAL_OR_BLOCK", "EXPEDITE_BUY"], default="WAIT_RETURN")
    p_c.add_argument("--delay-multiplier", type=float, default=1.0)
    p_c.set_defaults(func=_cmd_containers)

    p_f = sub.add_parser("fefo", help="运行批次与保质期 FEFO 消耗与损耗模拟")
    p_f.add_argument("--input-dir", required=True)
    p_f.add_argument("--output-dir", required=True)
    p_f.add_argument("--run-id", default="RUN_FEFO_CLI")
    p_f.add_argument("--horizon-end", default=None)
    p_f.set_defaults(func=_cmd_fefo)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
