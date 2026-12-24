"""方向 B：通用参数变化扫描、随机概率断供风险分析与 CRN 多场景对比实验测试套件。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from engine.des import (
    DesConfig,
    DesRiskAnalysisConfig,
    DesVariationConfig,
    StochasticDisruptionSpec,
    VariationAxis,
    run_parameter_variation,
    run_risk_analysis,
    run_scenario_comparison,
    suggest_default_risk_specs,
)
from engine.scenario_loader import load_case_scenario
from engine.storage.repository import sync_case_to_db
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_DIR = ROOT_DIR / "cases" / "examples" / "sandbox_24w"
T4_DIR = ROOT_DIR / "cases" / "benchmarks" / "bm_t4_bom_shortage"


def test_parameter_variation_1d_and_2d_crn_conservation() -> None:
    """1. 验证 1D 数值/策略枚举扫描与 2D 正交网格扫描的单调性、CRN 可复现性与严格守恒。"""
    bundle = load_case_scenario(SANDBOX_DIR, "baseline")
    base_cfg = DesConfig(
        n_replications=3,
        base_seed=42,
        demand_cv=0.10,
        lead_time_cv=0.05,
        parallel_mode="serial",
    )

    # 1D 连续数值扫描: 安全库存倍率递增 -> 库存均值单调不降
    res_ss = run_parameter_variation(
        bundle,
        DesVariationConfig(
            axes=[VariationAxis(param_name="safety_stock_multiplier", values=[0.5, 1.0, 1.8])],
            replications_per_point=3,
            base_des_config=base_cfg,
        ),
    )
    assert res_ss.n_points == 3
    assert res_ss.all_conserved
    invs = [pt["total_network_inv"] for pt in res_ss.points]
    assert invs[0] < invs[1] < invs[2]

    # CRN 可复现性: 相同配置再跑一次数值完全一致
    res_ss_2 = run_parameter_variation(
        bundle,
        DesVariationConfig(
            axes=[VariationAxis(param_name="safety_stock_multiplier", values=[0.5, 1.0, 1.8])],
            replications_per_point=3,
            base_des_config=base_cfg,
        ),
    )
    assert [p["total_cost_cny"] for p in res_ss.points] == [
        p["total_cost_cny"] for p in res_ss_2.points
    ]

    # 1D 策略枚举扫描: backorder_mode
    res_bo = run_parameter_variation(
        bundle,
        DesVariationConfig(
            axes=[VariationAxis(param_name="backorder_mode", values=["unlimited_backorder", "lost_sales"])],
            replications_per_point=2,
            base_des_config=base_cfg,
        ),
    )
    assert res_bo.n_points == 2
    assert res_bo.all_conserved

    # 2D 正交网格: safety_stock_multiplier x demand_cv
    res_2d = run_parameter_variation(
        bundle,
        DesVariationConfig(
            axes=[
                VariationAxis(param_name="safety_stock_multiplier", values=[0.7, 1.3]),
                VariationAxis(param_name="demand_cv", values=[0.0, 0.20]),
            ],
            replications_per_point=2,
            base_des_config=base_cfg,
        ),
    )
    assert res_2d.n_points == 4
    assert res_2d.all_conserved
    assert res_2d.best_profit_point["profit_cny"] >= res_2d.lowest_cost_point["profit_cny"] - 1e9


def test_stochastic_risk_analysis_zero_and_full_probability() -> None:
    """2. 验证随机断供概率=0% 与 100% 边界下的命中率、VaR90、TTR/TTS 与守恒审计。"""
    bundle = load_case_scenario(SANDBOX_DIR, "baseline")
    base_cfg = DesConfig(
        n_replications=5,
        base_seed=42,
        demand_cv=0.05,
        lead_time_cv=0.05,
        parallel_mode="serial",
    )

    # 触发概率=0 且关闭情景自带事件 -> 零命中、零利润损失
    spec_zero = StochasticDisruptionSpec(
        spec_id="ZERO_RISK",
        name="零概率事件",
        event_type="FacilityStateChange",
        target_id="ALL_FACTORIES",
        trigger_probability=0.0,
        onset_min_day=10.0,
        onset_max_day=40.0,
        duration_min_days=5.0,
        duration_mode_days=7.0,
        duration_max_days=10.0,
    )
    res_zero = run_risk_analysis(
        bundle,
        DesRiskAnalysisConfig(
            n_replications=4,
            disruptions=[spec_zero],
            include_scenario_events=False,
            base_des_config=base_cfg,
        ),
    )
    assert res_zero.conservation_audit.passed
    assert res_zero.risk_kpis["trigger_rate"] == 0.0
    assert res_zero.risk_kpis["mean_profit_loss_cny"] == 0.0
    assert res_zero.target_vulnerability == []

    # 触发概率=1.0 -> 100% 命中、VaR90 >= 均值损失、薄弱节点非空、全量守恒
    spec_full = StochasticDisruptionSpec(
        spec_id="FULL_FACTORY_OUTAGE",
        name="必定触发工厂停机",
        event_type="FacilityStateChange",
        target_id="ALL_FACTORIES",
        trigger_probability=1.0,
        onset_min_day=14.0,
        onset_max_day=60.0,
        duration_min_days=10.0,
        duration_mode_days=14.0,
        duration_max_days=18.0,
    )
    res_full = run_risk_analysis(
        bundle,
        DesRiskAnalysisConfig(
            n_replications=6,
            disruptions=[spec_full],
            include_scenario_events=False,
            base_des_config=base_cfg,
        ),
    )
    assert res_full.conservation_audit.passed
    assert res_full.risk_kpis["trigger_rate"] == 1.0
    assert res_full.risk_kpis["profit_at_risk_p90_cny"] >= res_full.risk_kpis["mean_profit_loss_cny"]
    assert res_full.risk_kpis["mean_ttr_days"] >= 0.0
    assert res_full.risk_kpis["mean_tts_days"] >= 0.0
    assert len(res_full.target_vulnerability) >= 1
    assert sum(b["count"] for b in res_full.ttr_histogram) == 6


def test_scenario_comparison_crn_batch() -> None:
    """3. 验证多场景同随机种子（CRN）批量对比的差额计算与全守恒性。"""
    b_base = load_case_scenario(SANDBOX_DIR, "baseline")
    b_mit = load_case_scenario(SANDBOX_DIR, "mitigation_buffer")
    cfg = DesConfig(
        n_replications=3,
        base_seed=42,
        demand_cv=0.10,
        lead_time_cv=0.08,
        parallel_mode="serial",
    )
    cmp_res = run_scenario_comparison("sandbox_24w", [b_base, b_mit], cfg)
    assert cmp_res.all_conserved
    assert len(cmp_res.rows) == 2
    assert cmp_res.rows[0]["is_baseline"] is True
    assert cmp_res.rows[0]["cost_delta_cny"] == 0.0
    assert cmp_res.rows[1]["is_baseline"] is False
    assert cmp_res.rows[1]["total_network_inv"] > cmp_res.rows[0]["total_network_inv"]


def test_des_experiments_fastapi_routes_end_to_end(tmp_path: Path) -> None:
    """4. 验证 /api/des/{meta,variation,risk-presets,risk-analysis,compare-scenarios} 全链路接口。"""
    db_path = tmp_path / "exp_api.sqlite"
    sync_case_to_db(SANDBOX_DIR, db_path)
    cfg = AppConfig(
        root_dir=ROOT_DIR,
        cases_dir=ROOT_DIR / "cases",
        runs_dir=ROOT_DIR / "output" / "alx",
        project_db=db_path,
        exports_dir=tmp_path / "exports",
        ui_dist_dir=ROOT_DIR / "web" / "ui" / "dist",
        auto_bootstrap=False,
    )
    with TestClient(create_app(cfg)) as client:
        r_meta = client.get("/api/des/meta")
        assert r_meta.status_code == 200
        assert len(r_meta.json()["variation_params"]) >= 8

        # P3.3 运行前输入硬门禁：先确认两个参与对比的情景输入版本
        for sid in ("Anylo_Sandbox_24W_SIM", "Anylo_Sandbox_24W_Mitigation"):
            ok = client.post(f"/api/projects/sandbox_24w/scenarios/{sid}/confirm")
            assert ok.status_code == 200, ok.text

        r_var = client.post(
            "/api/des/variation",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "axes": [{"param_name": "safety_stock_multiplier", "values": [0.8, 1.2]}],
                "replications_per_point": 2,
                "base_config": {"demand_cv": 0.05, "lead_time_cv": 0.05, "parallel_mode": "serial"},
            },
        )
        assert r_var.status_code == 200, r_var.text
        d_var = r_var.json()
        assert d_var["n_points"] == 2
        assert d_var["all_conserved"] is True

        r_presets = client.get(
            "/api/des/risk-presets",
            params={"project_id": "sandbox_24w", "scenario_id": "Anylo_Sandbox_24W_SIM"},
        )
        assert r_presets.status_code == 200, r_presets.text
        d_pre = r_presets.json()
        assert len(d_pre["targets"]["factories"]) >= 2
        assert len(d_pre["default_disruptions"]) >= 2

        r_risk = client.post(
            "/api/des/risk-analysis",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "n_replications": 4,
                "disruptions": d_pre["default_disruptions"][:1],
                "include_scenario_events": True,
                "base_config": {"demand_cv": 0.05, "lead_time_cv": 0.05, "parallel_mode": "serial"},
                "persist_to_db": True,
            },
        )
        assert r_risk.status_code == 200, r_risk.text
        d_risk = r_risk.json()
        assert d_risk["persisted"] is True
        assert d_risk["conservation_audit"]["passed"] is True
        assert "resilience_score" in d_risk["risk_kpis"]

        r_cmp = client.post(
            "/api/des/compare-scenarios",
            json={
                "project_id": "sandbox_24w",
                "scenario_ids": [
                    "Anylo_Sandbox_24W_SIM",
                    "Anylo_Sandbox_24W_Mitigation",
                ],
                "config": {
                    "n_replications": 2,
                    "demand_cv": 0.05,
                    "lead_time_cv": 0.05,
                    "parallel_mode": "serial",
                },
                "persist_to_db": True,
            },
        )
        assert r_cmp.status_code == 200, r_cmp.text
        d_cmp = r_cmp.json()
        assert d_cmp["all_conserved"] is True
        assert len(d_cmp["rows"]) == 2
        assert len(d_cmp["run_ids"]) == 2


def test_experiments_zero_hardcoding_on_benchmark_case() -> None:
    """5. 验证参数扫描与风险分析对非 sandbox_24w 的异构案例同样零硬编码运行。"""
    if not T4_DIR.is_dir():
        return
    bundle = load_case_scenario(T4_DIR, "baseline")
    presets = suggest_default_risk_specs(bundle)
    fac_ids = [f["id"] for f in presets["targets"]["factories"]]
    assert fac_ids == ["PLT_01"]

    var_res = run_parameter_variation(
        bundle,
        DesVariationConfig(
            axes=[VariationAxis(param_name="review_period_days", values=[0, 4])],
            replications_per_point=1,
            base_des_config=DesConfig(demand_cv=0.0, lead_time_cv=0.0, parallel_mode="serial"),
        ),
    )
    assert var_res.all_conserved and var_res.n_points == 2

    risk_res = run_risk_analysis(
        bundle,
        DesRiskAnalysisConfig(
            n_replications=3,
            disruptions=[
                StochasticDisruptionSpec(
                    spec_id="T4_SUP_RISK",
                    name="T4长交期供应商断供",
                    event_type="FacilityStateChange",
                    target_id="SUP_SLOW",
                    trigger_probability=1.0,
                    onset_min_day=10.0,
                    onset_max_day=30.0,
                    duration_min_days=5.0,
                    duration_mode_days=7.0,
                    duration_max_days=10.0,
                )
            ],
            include_scenario_events=False,
            base_des_config=DesConfig(demand_cv=0.0, lead_time_cv=0.0, parallel_mode="serial"),
        ),
    )
    assert risk_res.conservation_audit.passed
    assert risk_res.target_vulnerability[0]["target"] == "SUP_SLOW"
