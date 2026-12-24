"""阶段 3 M3.3 历史基线评估与参数校准单元测试。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
import yaml

from engine.calibration import (
    CalibrationConfig,
    CalibrationParamSpec,
    HistoricalBaseline,
    apply_calibration_multipliers,
    calibrate_baseline,
    evaluate_alx_vs_actuals,
    load_historical_baseline,
    render_calibration_signoff_markdown,
)
from engine.calibration.evaluator import _extract_fast_loop_sim_tables
from engine.parsers.alx_results import parse_alx_results_dir
from engine.scenario_loader import load_case_scenario
from engine.sop.fast_loop import run_fast_loop

ROOT = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT / "cases" / "examples" / "sandbox_24w"
ALX_BASE_RUN = ROOT / "output" / "alx" / "sandbox_24w" / "outputs" / "sim" / "base"


def _make_compact_case(dst_dir: Path, horizon_weeks: int = 4) -> Path:
    """从沙盘案例复制一个前 N 周的轻量案例目录以加速多轮反演测试。"""
    shutil.copytree(SANDBOX_CASE, dst_dir)
    case_yaml = yaml.safe_load((dst_dir / "case.yaml").read_text(encoding="utf-8"))
    case_yaml["horizon_weeks"] = horizon_weeks
    (dst_dir / "case.yaml").write_text(
        yaml.safe_dump(case_yaml, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    orders_path = dst_dir / "base" / "customer_demand_orders.csv"
    orders = pd.read_csv(orders_path)
    h_start = pd.Timestamp(case_yaml["horizon_start"])
    cutoff = h_start + pd.Timedelta(days=horizon_weeks * 7)
    created = pd.to_datetime(orders["order_created_at"], errors="coerce")
    if created.dt.tz is not None:
        created = created.dt.tz_localize(None)
    orders_sub = orders[created < cutoff].copy()
    if orders_sub.empty:
        orders_sub = orders.head(20).copy()
    orders_sub.to_csv(orders_path, index=False)
    return dst_dir


def _synthesize_actuals_dir(bundle, fast_res, actuals_dir: Path) -> Path:
    """将给定仿真结果导出为标准 historical actuals 目录（period_actuals.csv + cost_actuals.json）。"""
    actuals_dir.mkdir(parents=True, exist_ok=True)
    tables = _extract_fast_loop_sim_tables(bundle, fast_res)

    periods = [f"W{w:02d}" for w in range(1, bundle.manifest.horizon_weeks + 1)]
    avg_inv = float(tables["inv_df"]["expected_level"].sum())

    rows = []
    for pid in periods:
        ship_df = tables["actual_shipped_qty"]
        prod_df = tables["actual_produced_qty"]
        co_df = tables["actual_changeover_hours"]
        otif_df = tables["actual_otif"]
        lt_df = tables["actual_lead_time_hours"]

        ship_v = float(ship_df[ship_df["period_id"] == pid]["val"].sum()) if not ship_df.empty else 0.0
        prod_v = float(prod_df[prod_df["period_id"] == pid]["val"].sum()) if not prod_df.empty else 0.0
        co_v = float(co_df[co_df["period_id"] == pid]["val"].sum()) if not co_df.empty else 0.0
        otif_sub = otif_df[otif_df["period_id"] == pid]["val"] if not otif_df.empty else pd.Series(dtype=float)
        lt_sub = lt_df[lt_df["period_id"] == pid]["val"] if not lt_df.empty else pd.Series(dtype=float)

        rows.append(
            {
                "period_id": pid,
                "site_id": "ALL",
                "sku_family": "ALL",
                "actual_shipped_qty": round(ship_v, 4),
                "actual_produced_qty": round(prod_v, 4),
                "actual_avg_inventory": round(avg_inv, 4),
                "actual_otif": round(float(otif_sub.mean()) if not otif_sub.empty else 1.0, 6),
                "actual_changeover_hours": round(co_v, 4),
                "actual_lead_time_hours": round(float(lt_sub.mean()) if not lt_sub.empty else 0.0, 4),
            }
        )

    pd.DataFrame(rows).to_csv(actuals_dir / "period_actuals.csv", index=False)

    cb = fast_res.cost_breakdown_cny
    cost_payload = {
        "currency": "CNY",
        "production_cost": round(float(cb.get("production_cost_cny", 0.0)), 2),
        "transportation_cost": round(float(cb.get("transport_cost_cny", 0.0)), 2),
        "changeover_cost": round(float(tables["sim_co_cost_cny"]), 2),
        "inventory_holding_cost": round(float(cb.get("holding_cost_cny", 0.0)), 2),
        "total_cost": round(float(fast_res.summary.get("total_cost_cny", 0.0)), 2),
    }
    (actuals_dir / "cost_actuals.json").write_text(
        json.dumps(cost_payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return actuals_dir


def test_injected_bias_inversion_and_overlay_export(tmp_path: Path) -> None:
    case_dir = _make_compact_case(tmp_path / "case_4w", horizon_weeks=4)
    base_bundle = load_case_scenario(case_dir, "baseline")

    # 注入人为真值偏移：换型×1.6、库存×0.7、运价×1.4、提前期×1.5
    truth_mults = {
        "lead_time": 1.5,
        "changeover_time": 1.6,
        "inventory": 0.7,
        "transport_cost": 1.4,
    }
    truth_bundle = apply_calibration_multipliers(base_bundle, truth_mults)
    truth_res = run_fast_loop(
        truth_bundle,
        max_iters=2,
        seed=42,
        info_delay_weeks=1,
        validate_contracts=False,
        max_vrp_seconds_per_wave=1,
    )
    actuals_dir = _synthesize_actuals_dir(truth_bundle, truth_res, tmp_path / "actuals")
    historical = load_historical_baseline(actuals_dir, default_currency="CNY")

    cfg = CalibrationConfig(max_rounds=2, max_evals=36, seed=42, fast_loop_max_iters=2, max_vrp_seconds_per_wave=1)
    calib = calibrate_baseline(base_bundle, historical, config=cfg)

    assert calib.total_evals <= 36
    assert calib.calibrated_eval.overall_loss < calib.baseline_eval.overall_loss * 0.5
    assert calib.calibrated_eval.overall_loss < 0.08

    bm = calib.best_multipliers
    assert bm["changeover_time_multiplier"] > 1.25
    assert bm["inventory_multiplier"] < 0.90
    assert bm["transport_cost_multiplier"] > 1.15
    assert bm["lead_time_multiplier"] > 1.15

    # 验证导出的 calibrated_baseline.yaml 可被 load_case_scenario 直接加载
    overlay_path = case_dir / "scenarios" / "calibrated_baseline.yaml"
    overlay_path.write_text(
        yaml.safe_dump(calib.calibrated_overlay, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    loaded_cal = load_case_scenario(case_dir, "calibrated_baseline")
    assert loaded_cal.scenario_id == f"{base_bundle.scenario_id}_calibrated"
    assert not loaded_cal.inventory_policies.empty

    md = render_calibration_signoff_markdown(calib)
    assert "# 基线校准签收单" in md
    assert "单维灵敏度扫描概览" in md
    assert len(calib.baseline_eval.diagnoses) >= 1


@pytest.mark.skipif(not ALX_BASE_RUN.is_dir(), reason="未检测到 output/scenarios/runs/base 实跑产物")
def test_evaluate_alx_vs_actuals_currency_alignment() -> None:
    alx_metrics = parse_alx_results_dir(ALX_BASE_RUN, scenario_id="base")
    sl_ratio = float(alx_metrics.service_level_summary["orders_end_mean"])

    pa = pd.DataFrame(
        [
            {
                "period_id": "ALL",
                "actual_produced_qty": float(alx_metrics.total_produced_qty or 0.0),
                "actual_changeover_hours": float(alx_metrics.changeover_total_hours or 0.0),
                "actual_otif": sl_ratio,
                "actual_avg_inventory": float((alx_metrics.inventory_summary or {}).get("mean", 0.0)),
            }
        ]
    )
    costs_usd = {
        "production_cost": float(alx_metrics.pnl.get("Production Cost", 0.0)),
        "transportation_cost": float(alx_metrics.pnl.get("Transportation Cost", 0.0)),
        "changeover_cost": float(alx_metrics.pnl.get("Changeover Cost", alx_metrics.changeover_total_cost or 0.0)),
        "inventory_holding_cost": float(alx_metrics.pnl.get("Inventory Carrying Cost", 0.0)),
        "total_cost": float(alx_metrics.total_cost or 0.0),
    }

    ev_usd = evaluate_alx_vs_actuals(
        alx_metrics,
        HistoricalBaseline(period_actuals=pa, cost_actuals=costs_usd, currency="USD"),
        alx_currency="USD",
        cny_per_usd=7.2,
    )
    assert ev_usd.engine_kind == "alx"
    assert ev_usd.currency == "USD"
    assert ev_usd.overall_loss < 1e-4

    costs_cny = {k: round(v * 7.2, 4) for k, v in costs_usd.items()}
    ev_cny = evaluate_alx_vs_actuals(
        alx_metrics,
        HistoricalBaseline(period_actuals=pa, cost_actuals=costs_cny, currency="CNY"),
        alx_currency="USD",
        cny_per_usd=7.2,
    )
    assert ev_cny.currency == "CNY"
    assert ev_cny.overall_loss < 1e-4


def test_apply_multipliers_pure_and_locked_param(tmp_path: Path) -> None:
    case_dir = _make_compact_case(tmp_path / "case_pure", horizon_weeks=2)
    bundle = load_case_scenario(case_dir, "baseline")

    orig_co_sum = float(bundle.changeover_matrix["changeover_minutes"].sum())
    orig_inv_sum = float(bundle.inventory_policies["safety_stock_s"].sum())

    scaled = apply_calibration_multipliers(bundle, {"changeover_time": 1.5, "inventory": 0.8})
    assert float(bundle.changeover_matrix["changeover_minutes"].sum()) == pytest.approx(orig_co_sum)
    assert float(bundle.inventory_policies["safety_stock_s"].sum()) == pytest.approx(orig_inv_sum)
    assert float(scaled.changeover_matrix["changeover_minutes"].sum()) == pytest.approx(orig_co_sum * 1.5, rel=1e-3)

    truth_res = run_fast_loop(bundle, max_iters=2, validate_contracts=False, max_vrp_seconds_per_wave=1)
    actuals_dir = _synthesize_actuals_dir(bundle, truth_res, tmp_path / "actuals_pure")
    hist = load_historical_baseline(actuals_dir)

    cfg = CalibrationConfig(
        params=[
            CalibrationParamSpec(name="co", target="changeover_time", locked=True, initial_val=1.25),
            CalibrationParamSpec(name="inv", target="inventory", min_val=0.8, max_val=1.2, grid_points=3),
        ],
        max_rounds=1,
        max_evals=8,
    )
    res = calibrate_baseline(bundle, hist, config=cfg)
    assert res.best_multipliers["co"] == pytest.approx(1.25)
    assert res.total_evals <= 8


def test_run_calibration_cli(tmp_path: Path) -> None:
    case_dir = _make_compact_case(tmp_path / "case_cli", horizon_weeks=3)
    base_bundle = load_case_scenario(case_dir, "baseline")
    truth_bundle = apply_calibration_multipliers(base_bundle, {"inventory": 0.75, "changeover_time": 1.5})
    truth_res = run_fast_loop(truth_bundle, max_iters=2, validate_contracts=False, max_vrp_seconds_per_wave=1)
    actuals_dir = _synthesize_actuals_dir(truth_bundle, truth_res, tmp_path / "actuals_cli")

    cfg_path = tmp_path / "calib_cfg.yaml"
    cfg_path.write_text(
        yaml.safe_dump({"max_rounds": 1, "max_evals": 16, "fast_loop_max_iters": 2}, sort_keys=False),
        encoding="utf-8",
    )
    out_dir = tmp_path / "out_cli"
    apply_yaml = case_dir / "scenarios" / "calibrated_baseline.yaml"

    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "run_calibration.py"),
        "--case",
        str(case_dir),
        "--scenario",
        "baseline",
        "--actuals-dir",
        str(actuals_dir),
        "--calib-cfg",
        str(cfg_path),
        "--out-dir",
        str(out_dir),
        "--apply-yaml",
        str(apply_yaml),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert (out_dir / "calibration_signoff.md").is_file()
    assert (out_dir / "calibration_signoff.json").is_file()
    assert apply_yaml.is_file()
    assert load_case_scenario(case_dir, "calibrated_baseline").scenario_id == f"{base_bundle.scenario_id}_calibrated"
