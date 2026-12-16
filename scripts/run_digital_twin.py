"""阶段 6 运营级数字孪生 CLI 工具（快照滚动推演 + 分级预警 + 应急对策权衡）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.scenario_loader import load_case_scenario  # noqa: E402
from engine.twin import (  # noqa: E402
    AlertThresholds,
    TwinAlert,
    derive_countermeasures_for_alert,
    evaluate_alerts,
    evaluate_countermeasures,
    load_snapshot,
    run_rolling_forecast,
)


def _cmd_rolling(args: argparse.Namespace) -> int:
    bundle = load_case_scenario(Path(args.case_dir), args.scenario)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    thresholds = AlertThresholds()

    snapshots = [load_snapshot(Path(p)) for p in args.snapshot]
    snapshots.sort(key=lambda s: s.as_of)

    prev_alerts: list[TwinAlert] = []
    period_summaries: list[dict[str, Any]] = []
    for sn in snapshots:
        forecast = run_rolling_forecast(
            base_bundle=bundle,
            snapshot=sn,
            max_iters=args.max_iters,
            seed=args.seed,
        )
        rep = evaluate_alerts(forecast, thresholds=thresholds, previous_alerts=prev_alerts)
        prev_alerts = rep.active_alerts
        forecast.projected_inventory_df.to_csv(
            out_dir / f"{sn.snapshot_id}_projected_inventory.csv", index=False, encoding="utf-8-sig"
        )
        forecast.line_load_df.to_csv(
            out_dir / f"{sn.snapshot_id}_line_load.csv", index=False, encoding="utf-8-sig"
        )
        (out_dir / f"{sn.snapshot_id}_alerts.json").write_text(
            json.dumps(
                {
                    "summary": rep.summary,
                    "active_alerts": [a.model_dump() for a in rep.active_alerts],
                    "resolved_alerts": [a.model_dump() for a in rep.resolved_alerts],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        period_summaries.append(
            {
                "snapshot_id": sn.snapshot_id,
                "as_of": forecast.as_of,
                "elapsed_seconds": forecast.elapsed_seconds,
                "kpis": forecast.fast_result.summary,
                "alerts": rep.summary,
            }
        )

    (out_dir / "rolling_series_summary.json").write_text(
        json.dumps(period_summaries, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"status": "COMPLETED", "periods": period_summaries}, ensure_ascii=False, indent=2))
    return 0


def _cmd_countermeasures(args: argparse.Namespace) -> int:
    bundle = load_case_scenario(Path(args.case_dir), args.scenario)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    snapshot = load_snapshot(Path(args.snapshot))

    forecast = run_rolling_forecast(
        base_bundle=bundle,
        snapshot=snapshot,
        max_iters=args.max_iters,
        seed=args.seed,
    )
    rep = evaluate_alerts(forecast)
    if rep.active_alerts:
        chosen = rep.active_alerts[0]
        if args.alert_type:
            matched = [a for a in rep.active_alerts if a.alert_type == args.alert_type]
            if matched:
                chosen = matched[0]
    else:
        chosen = TwinAlert(
            alert_id="ALT_CLI_DEFAULT",
            fingerprint="SUPPLY_DISRUPTION_WINDOW:NETWORK:*",
            snapshot_id=forecast.snapshot_id,
            as_of=forecast.as_of,
            alert_type="SUPPLY_DISRUPTION_WINDOW",
            severity="INFO",
            entity_type="NETWORK",
            entity_id="NETWORK",
            metric_name="otif_ratio",
            observed_value=float(forecast.fast_result.summary.get("otif_ratio", 1.0)),
            threshold_value=0.95,
            estimated_financial_impact_cny=0.0,
            summary_zh="应急预案比选",
        )

    specs = derive_countermeasures_for_alert(chosen, forecast.rolling_bundle)
    tradeoff = evaluate_countermeasures(
        base_forecast=forecast,
        specs=specs,
        alert=chosen,
        max_iters=args.max_iters,
        seed=args.seed,
    )
    df = tradeoff.to_dataframe()
    if not df.empty:
        df.to_csv(out_dir / f"{snapshot.snapshot_id}_countermeasures.csv", index=False, encoding="utf-8-sig")
    (out_dir / f"{snapshot.snapshot_id}_countermeasures.json").write_text(
        json.dumps(tradeoff.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(tradeoff.to_dict(), ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Anylo 阶段 6 运营级数字孪生 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_r = sub.add_parser("rolling", help="运行单期或连续多期快照滚动推演与预警评估")
    p_r.add_argument("--case-dir", required=True)
    p_r.add_argument("--scenario", default="baseline")
    p_r.add_argument("--snapshot", nargs="+", required=True)
    p_r.add_argument("--output-dir", required=True)
    p_r.add_argument("--max-iters", type=int, default=2)
    p_r.add_argument("--seed", type=int, default=42)
    p_r.set_defaults(func=_cmd_rolling)

    p_c = sub.add_parser("countermeasures", help="针对预警自动派生对策并输出量化权衡表")
    p_c.add_argument("--case-dir", required=True)
    p_c.add_argument("--scenario", default="baseline")
    p_c.add_argument("--snapshot", required=True)
    p_c.add_argument("--output-dir", required=True)
    p_c.add_argument("--alert-type", default=None)
    p_c.add_argument("--max-iters", type=int, default=2)
    p_c.add_argument("--seed", type=int, default=42)
    p_c.set_defaults(func=_cmd_countermeasures)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
