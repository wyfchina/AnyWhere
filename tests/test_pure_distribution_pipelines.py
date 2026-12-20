"""步骤 4 验证：纯分销物流网络（零工厂/零产线/零 BOM）全链路 5 大管线与 API 端到端测试。"""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from engine.des.contracts import DesConfig
from engine.des.experiments import run_scenario_comparison
from engine.orchestrator import run_fast_loop
from engine.routing.gfa import run_gfa_k_sweep
from engine.storage.repository import load_bundle_from_db
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_EXAMPLE_DIR = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def test_pure_distribution_network_all_pipelines(tmp_path: Path) -> None:
    """在纯分销零工厂工程上端到端验证 DES 5 实验、S&OP、快循环+VRP、GFA 与 AI 治理。"""
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    examples_dir = cases_dir / "examples"
    examples_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SANDBOX_EXAMPLE_DIR, examples_dir / "sandbox_24w")

    cfg = AppConfig(
        root_dir=ROOT_DIR,
        project_db=tmp_path / "project.sqlite",
        cases_dir=cases_dir,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "no_dist",
        auto_bootstrap=True,
        examples_dir=examples_dir,
    )

    with TestClient(create_app(cfg)) as client:
        r_create = client.post(
            "/api/projects",
            json={
                "project_id": "dist_e2e",
                "template_id": "distribution_only",
                "description": "步骤 4 纯分销全管线回归",
                "horizon_weeks": 12,
            },
        )
        assert r_create.status_code == 200, r_create.text
        pid = r_create.json()["project_id"]
        sid = r_create.json()["scenarios"][0]
        bundle = load_bundle_from_db(cfg.project_db, pid, sid)
        assert bundle.production_lines.empty
        assert bundle.bom.empty

        # 1. DES 单次 + 参数变化 + 寻优 + 风险预设与随机风险分析 + 场景对比
        r_des = client.post(
            "/api/des/run",
            json={"project_id": pid, "scenario_id": sid, "replications": 2, "seed": 42},
        )
        assert r_des.status_code == 200, r_des.text
        des_data = r_des.json()
        des_run_id = des_data["run_id"]
        assert des_data["conservation_audit"]["passed"] is True
        assert des_data["pnl_balanced"] is True
        assert des_data["pnl"]["Inventory Spend"] > 0
        assert des_data["pnl"]["Profit"] > 0
        # 订单级 OTIF 在 /api/des/run 的契约键为 orders_end_mean（engine/des/runner.py）；
        # otif 只是 /api/des/optimize 的 best_summary 与 variation 点位使用的别名
        assert des_data["service_level_summary"]["orders_end_mean"] >= 0.90

        r_var = client.post(
            "/api/des/variation",
            json={
                "project_id": pid,
                "scenario_id": sid,
                "axes": [{"param_name": "safety_stock_multiplier", "values": [0.8, 1.2]}],
                "replications_per_point": 1,
            },
        )
        assert r_var.status_code == 200, r_var.text
        assert r_var.json()["all_conserved"] is True
        assert len(r_var.json()["points"]) == 2

        r_opt = client.post(
            "/api/des/optimize",
            json={
                "project_id": pid,
                "scenario_id": sid,
                "max_evals": 3,
                "replications_per_eval": 1,
                "confirm_replications": 1,
            },
        )
        assert r_opt.status_code == 200, r_opt.text
        assert r_opt.json()["best_summary"]["otif"] >= 0.9

        r_presets = client.get("/api/des/risk-presets", params={"project_id": pid, "scenario_id": sid})
        assert r_presets.status_code == 200, r_presets.text
        presets = r_presets.json()
        assert presets["targets"]["factories"] == []
        assert any(d["spec_id"] == "RISK_DC_OUTAGE" for d in presets["default_disruptions"])
        sup_rule = next(d for d in presets["default_disruptions"] if d["spec_id"] == "RISK_SUPPLIER_DISRUPT")
        assert "原料" not in sup_rule["name"]

        r_risk = client.post(
            "/api/des/risk-analysis",
            json={"project_id": pid, "scenario_id": sid, "replications": 3, "seed": 42},
        )
        assert r_risk.status_code == 200, r_risk.text
        assert r_risk.json()["conservation_audit"]["passed"] is True

        cmp_res = run_scenario_comparison(
            pid,
            [bundle, bundle],
            config=DesConfig(replications=1, seed=42),
        )
        assert cmp_res.all_conserved is True
        assert len(cmp_res.rows) == 2

        # 2. S&OP 18 月四策略优化 + IIS 诊断 + 代表周标定 + ALX NO/GFA 导出
        r_sop_meta = client.get("/api/sop/meta", params={"project_id": pid, "scenario_id": sid})
        assert r_sop_meta.status_code == 200, r_sop_meta.text

        r_sop = client.post(
            "/api/sop/plan",
            json={
                "project_id": pid,
                "scenario_id": sid,
                "horizon_months": 18,
                "compare_all": True,
                "solver_preference": "CBC",
            },
        )
        assert r_sop.status_code == 200, r_sop.text
        sop_data = r_sop.json()
        assert sop_data["summary"]["solver_status"] == "OPTIMAL"
        assert sop_data["summary"]["fill_rate"] >= 0.98
        assert sop_data["summary"]["prod_overflow_months"] == 0
        assert sop_data["active_result"]["cost_breakdown_cny"]["procurement_cost_cny"] > 0
        assert sop_data["summary"]["gross_margin_cny"] > 0
        heatmap_groups = {row["group"] for row in sop_data["active_result"]["heatmap"]}
        assert heatmap_groups == {"WAREHOUSE", "TRANSPORT"}

        r_iis = client.post(
            "/api/sop/diagnose-iis",
            json={"project_id": pid, "scenario_id": sid, "solver_preference": "CBC"},
        )
        assert r_iis.status_code == 200, r_iis.text
        assert r_iis.json()["feasible"] is True

        r_cal = client.post("/api/sop/calibrate", json={"project_id": pid, "scenario_id": sid})
        assert r_cal.status_code == 200, r_cal.text
        cal_data = r_cal.json()
        assert cal_data["shopfloor_calibration"]["orders_count"] == 0
        assert cal_data["lastmile_calibration"]["total_routes"] > 0

        for exp_type in ("NO", "GFA"):
            r_exp = client.post(
                "/api/sop/export-alx",
                json={"project_id": pid, "scenario_id": sid, "export_type": exp_type},
            )
            assert r_exp.status_code == 200, r_exp.text
            assert Path(r_exp.json()["file_path"]).is_file()

        # 3. 快循环 + 末端 VRP + 跨层契约校验
        fl = run_fast_loop(
            bundle,
            max_iters=3,
            validate_contracts=True,
            project_db=cfg.project_db,
        )
        assert fl.converged is True
        assert fl.validation_passed is True, fl.validation_errors
        assert fl.plant_orders_df.empty
        assert fl.wo_feedback_df.empty
        assert len(fl.interplant_flows_df) == len(bundle.demand_orders)
        assert len(fl.lastmile_schedule_df) == len(bundle.demand_orders)
        assert fl.cost_breakdown_cny["procurement_cost_cny"] > 0
        assert fl.cost_breakdown_cny["production_cost_cny"] == 0
        assert fl.summary["otif_ratio"] >= 0.85

        # 4. 真实路网 OD 矩阵 + GFA 选址 & K 扫描
        r_od = client.post("/api/routing/od-matrix", json={"project_id": pid, "scenario_id": sid})
        assert r_od.status_code == 200, r_od.text
        assert r_od.json()["lanes_evaluated"] == 6

        r_gfa = client.post("/api/routing/gfa", json={"project_id": pid, "scenario_id": sid, "n_dcs": 2})
        assert r_gfa.status_code == 200, r_gfa.text
        assert r_gfa.json()["result"]["solver_status"] == "OPTIMAL"

        sweep = run_gfa_k_sweep(bundle, k_min=1, k_max=3)
        assert len(sweep) == 3

        # 5. AI 治理审查 + Studio + Analytics + HTML 报告 + 数字孪生滚动预测
        r_etl = client.post("/api/studio/etl-check", json={"project_id": pid, "scenario_id": sid})
        assert r_etl.status_code == 200 and r_etl.json()["passed"] is True

        r_gov = client.post(
            "/api/governance/review",
            json={"project_id": pid, "scenario_id": sid, "run_id": des_run_id},
        )
        assert r_gov.status_code == 200, r_gov.text
        gov_data = r_gov.json()
        assert len(gov_data["compliance_checks"]) == 7
        sp_ins = next(
            (ins for ins in gov_data["knowledge_insights"] if ins["insight_id"] == "KN_SINGLE_POINT_RESILIENCE"),
            None,
        )
        assert sp_ins is not None and "单厂专产" not in sp_ins["mechanism_explanation"]

        for url, params in (
            ("/api/analytics/gis", {"project_id": pid, "scenario_id": sid, "run_id": des_run_id}),
            ("/api/analytics/timeseries", {"project_id": pid, "run_ids": des_run_id}),
            ("/api/analytics/shopfloor", {"project_id": pid, "run_ids": des_run_id}),
            ("/api/analytics/operations", {"project_id": pid, "run_id": des_run_id}),
            ("/api/analytics/traces", {"project_id": pid, "run_id": fl.run_id}),
        ):
            ra = client.get(url, params=params)
            assert ra.status_code == 200, f"{url} -> {ra.status_code}: {ra.text}"

        r_rep = client.post("/api/reports/export", json={"project_id": pid, "run_ids": [des_run_id]})
        assert r_rep.status_code == 200

        r_twin = client.post(
            "/api/twin/rolling-forecast",
            json={
                "project_id": pid,
                "scenario_id": sid,
                "snapshot": {
                    "snapshot_id": "SNAP_DIST_E2E",
                    "as_of": "2026-01-08T08:00:00+08:00",
                    "horizon_weeks": 4,
                },
            },
        )
        assert r_twin.status_code == 200, r_twin.text
        assert r_twin.json()["summary"]["otif_ratio"] >= 0.85
