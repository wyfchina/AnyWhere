"""阶段 3 M3.3：历史真实年度基线评估与参数自动校准 CLI。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.calibration import (  # noqa: E402
    CalibrationConfig,
    calibrate_baseline,
    evaluate_alx_vs_actuals,
    load_historical_baseline,
    render_calibration_signoff_markdown,
)
from engine.parsers.alx_results import parse_alx_results_dir  # noqa: E402
from engine.scenario_loader import load_case_scenario  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="历史年度基线误差评估与四维参数校准")
    parser.add_argument("--case", type=Path, required=True, help="案例目录（含 case.yaml）")
    parser.add_argument("--scenario", type=str, default="baseline", help="基线情景名（默认 baseline）")
    parser.add_argument("--actuals-dir", type=Path, required=True, help="历史真值目录（含 period_actuals.csv）")
    parser.add_argument("--calib-cfg", type=Path, default=None, help="校准配置 YAML（可选）")
    parser.add_argument("--alx-results-dir", type=Path, default=None, help="可选 anyLogistix 导出结果目录")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "output" / "calibration", help="签收单输出目录")
    parser.add_argument("--apply-yaml", type=Path, default=None, help="calibrated_baseline.yaml 输出路径")
    args = parser.parse_args()

    bundle = load_case_scenario(args.case, args.scenario)
    historical = load_historical_baseline(args.actuals_dir, default_currency=bundle.manifest.currency)
    cfg = CalibrationConfig.from_yaml(args.calib_cfg) if args.calib_cfg else CalibrationConfig()

    result = calibrate_baseline(bundle, historical, config=cfg)

    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    yaml_out = args.apply_yaml or (out_dir / "calibrated_baseline.yaml")
    yaml_out.parent.mkdir(parents=True, exist_ok=True)
    yaml_out.write_text(
        yaml.safe_dump(result.calibrated_overlay, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    signoff_dict = result.to_signoff_dict()
    if args.alx_results_dir is not None:
        alx_metrics = parse_alx_results_dir(args.alx_results_dir, scenario_id=args.scenario)
        alx_eval = evaluate_alx_vs_actuals(alx_metrics, historical, manifest=bundle.manifest)
        signoff_dict["alx_eval"] = alx_eval.to_dict()

    (out_dir / "calibration_signoff.json").write_text(
        json.dumps(signoff_dict, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    (out_dir / "calibration_signoff.md").write_text(
        render_calibration_signoff_markdown(result),
        encoding="utf-8",
    )

    print(f"scenario={result.scenario_id} evals={result.total_evals}")
    print(f"loss: {result.baseline_eval.overall_loss:.4f} -> {result.calibrated_eval.overall_loss:.4f}")
    print(f"best_multipliers={result.best_multipliers}")
    print(f"outputs={out_dir}, overlay={yaml_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
