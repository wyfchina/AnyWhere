"""分权式 AI 异常诊断、规则合规、对抗式前提证伪与非否决门控签批测试套件。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from engine.ai_governance import (
    GovernanceThresholds,
    build_isolated_evidence_slices,
    run_governance_review,
)
from engine.des import DesConfig, run_des_experiment
from engine.scenario_loader import load_case_scenario
from engine.storage.repository import sync_case_to_db
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_DIR = ROOT_DIR / "cases" / "examples" / "sandbox_24w"
T4_DIR = ROOT_DIR / "cases" / "benchmarks" / "bm_t4_bom_shortage"


def test_four_role_isolation_slices_and_sha256_fingerprints() -> None:
    """1. 验证四角色数据隔离：各自仅看到白名单字段，无交叉污染，且生成独立 64 位 SHA-256 指纹。"""
    bundle = load_case_scenario(SANDBOX_DIR, "baseline")
    des_res = run_des_experiment(
        bundle,
        config=DesConfig(n_replications=2, demand_cv=0.10, lead_time_cv=0.05, parallel_mode="serial"),
    )
    run_summary = {
        "pnl": des_res.pnl,
        "total_cost": des_res.total_cost,
        "pnl_balanced": des_res.pnl_balanced,
        "service_level_summary": des_res.service_level_summary,
        "inventory_summary": des_res.inventory_summary,
        "fulfillment_summary": des_res.fulfillment_summary,
        "shipments_summary": des_res.shipments_summary,
        "bullwhip_summary": des_res.bullwhip_summary,
        "line_stats": des_res.line_stats,
        "changeover_total_hours": des_res.changeover_total_hours,
        "events_triggered_count": des_res.events_triggered_count,
        "conservation_audit": {"passed": True, "max_abs_error": 0.0},
        "des_config": des_res.config.model_dump(),
    }

    slices, audits = build_isolated_evidence_slices(
        bundle=bundle,
        run_summary=run_summary,
        run_meta={"backend": "DES_NATIVE", "native_currency": "CNY"},
    )
    assert len(audits) == 4
    digests = {a.slice_sha256 for a in audits}
    assert len(digests) == 4
    for a in audits:
        assert len(a.slice_sha256) == 64

    # 知识拓展切片不可泄露财务盈亏与合规配置
    assert "pnl_cny" not in slices["knowledge_expander"]
    assert "profit_cny" not in slices["knowledge_expander"]
    # 异常诊断切片不可泄露单源目录与本地编辑表
    assert "single_source_raw_items" not in slices["anomaly_diagnoser"]
    assert "locally_edited_tables" not in slices["anomaly_diagnoser"]
    # 合规审计切片不可泄露需求 CV 与前提攻击参数
    assert "demand_cv" not in slices["compliance_auditor"]
    # 红军前提证伪切片不可泄露异常结论或本地编辑表
    assert "locally_edited_tables" not in slices["premise_falsifier"]
    assert "trace_root_causes" not in slices["premise_falsifier"]


def test_deterministic_optimism_triggers_falsification_and_three_stage_compliance() -> None:
    """2. 验证零波动/无限等待/关停机配置触发红军前提攻击，且合规规则均输出三段式中文说明。"""
    bundle = load_case_scenario(SANDBOX_DIR, "baseline")
    des_res = run_des_experiment(
        bundle,
        config=DesConfig(
            n_replications=1,
            demand_cv=0.0,
            lead_time_cv=0.0,
            enable_disruptions=False,
            backorder_mode="unlimited_backorder",
            parallel_mode="serial",
        ),
    )
    run_summary = {
        "pnl": des_res.pnl,
        "total_cost": des_res.total_cost,
        "pnl_balanced": des_res.pnl_balanced,
        "service_level_summary": des_res.service_level_summary,
        "inventory_summary": des_res.inventory_summary,
        "fulfillment_summary": des_res.fulfillment_summary,
        "shipments_summary": des_res.shipments_summary,
        "bullwhip_summary": des_res.bullwhip_summary,
        "line_stats": des_res.line_stats,
        "changeover_total_hours": des_res.changeover_total_hours,
        "events_triggered_count": des_res.events_triggered_count,
        "conservation_audit": {"passed": True, "max_abs_error": 0.0},
        "des_config": des_res.config.model_dump(),
    }

    pkt = run_governance_review(
        bundle=bundle,
        project_id="sandbox_24w",
        run_id=des_res.run_id,
        run_summary=run_summary,
        run_meta={"backend": "DES_NATIVE", "native_currency": "CNY"},
        thresholds=GovernanceThresholds(),
    )

    assert pkt.gate_summary.gate_status == "CHALLENGE_REQUIRED"
    assert pkt.gate_summary.mandatory_count >= 2
    assert "不对商业决策行使硬否决权" in pkt.gate_summary.non_veto_statement

    ch_ids = {c.challenge_id for c in pkt.premise_challenges}
    assert "FAL_DETERMINISTIC_ILLUSION" in ch_ids
    assert "FAL_ZERO_DISRUPTION" in ch_ids
    assert "FAL_INFINITE_PATIENCE" in ch_ids

    for item in pkt.compliance_checks:
        assert len(item.when_triggered.strip()) > 5
        assert len(item.system_action.strip()) > 5
        assert len(item.field_guidance.strip()) > 5


def test_governance_non_veto_signoff_gate_and_sqlite_persistence(tmp_path: Path) -> None:
    """3. 验证门控只行强制质询不行硬否决：漏答质询拦截(400)，补全回应后可担责放行入库。"""
    db_path = tmp_path / "gov_test.sqlite"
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
        # P3.3 运行前输入硬门禁：先确认输入版本
        ok = client.post("/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/confirm")
        assert ok.status_code == 200, ok.text
        r_des = client.post(
            "/api/des/run",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "config": {
                    "n_replications": 1,
                    "demand_cv": 0.0,
                    "lead_time_cv": 0.0,
                    "enable_disruptions": False,
                    "backorder_mode": "unlimited_backorder",
                    "parallel_mode": "serial",
                },
                "persist_to_db": True,
            },
        )
        assert r_des.status_code == 200, r_des.text
        run_id = r_des.json()["run_id"]

        r_rev = client.post(
            "/api/governance/review",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "run_id": run_id,
            },
        )
        assert r_rev.status_code == 200, r_rev.text
        pkt = r_rev.json()
        review_id = pkt["review_id"]
        assert pkt["governance_engine_version"] == "deterministic-rules-v1"
        assert pkt["explanation_mode"] == "READ_ONLY_RULE_EXPLANATION"
        assert all(anomaly["causal_status"] == "NOT_ESTABLISHED" for anomaly in pkt["anomalies"])
        assert all(anomaly["evidence_refs"] for anomaly in pkt["anomalies"])
        mandatory = pkt["mandatory_challenges"]
        assert len(mandatory) >= 2
        assert pkt["gate_summary"]["gate_status"] == "CHALLENGE_REQUIRED"

        # 漏答质询直接试图放行 -> 必须被门控要求补全质询回应 (HTTP 400)
        r_bad = client.post(
            f"/api/governance/reviews/{review_id}/signoff",
            json={
                "decision": "APPROVE_WITH_RISK",
                "decider_name": "王总监",
                "decider_role": "供应链总监",
                "rationale": "旺季保供优先",
                "accepted_risk_statement": "承担潜在加班费",
                "responses": [],
            },
        )
        assert r_bad.status_code == 400

        # 逐项回应所有必答质询并签署代价声明 -> 顺利放行（无硬否决）
        full_responses = [
            {
                "challenge_id": ch["challenge_id"],
                "stance": "ACCEPT_RISK",
                "response_text": "已核查线下安全缓冲并由事业部承担潜在加急成本。",
            }
            for ch in mandatory
        ]
        r_ok = client.post(
            f"/api/governance/reviews/{review_id}/signoff",
            json={
                "decision": "APPROVE_WITH_RISK",
                "decider_name": "王总监",
                "decider_role": "供应链总监",
                "rationale": "当前客户交付窗口紧急，核验风险可控后予以降级放行。",
                "accepted_risk_statement": "若发生断供或波动缺货，由计划与采购联合承担空运与加班后果。",
                "responses": full_responses,
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        upd_rev = r_ok.json()["review"]
        assert upd_rev["gate_summary"]["gate_status"] == "RELEASED_WITH_SIGN_OFF"
        assert len(upd_rev["signoffs"]) == 1

        # 从数据库回查列表与详情保持一致
        r_list = client.get("/api/governance/reviews", params={"project_id": "sandbox_24w"})
        assert r_list.status_code == 200
        assert any(it["review_id"] == review_id and it["gate_status"] == "RELEASED_WITH_SIGN_OFF" for it in r_list.json()["reviews"])

        r_get = client.get(f"/api/governance/reviews/{review_id}")
        assert r_get.status_code == 200
        assert r_get.json()["gate_summary"]["gate_status"] == "RELEASED_WITH_SIGN_OFF"


def test_governance_zero_hardcoding_on_benchmark_case(tmp_path: Path) -> None:
    """4. 验证治理引擎在非 sandbox_24w 的异构案例 (bm_t4_bom_shortage) 上零硬编码运行。"""
    if not T4_DIR.is_dir():
        return
    db_path = tmp_path / "gov_t4.sqlite"
    sync_case_to_db(T4_DIR, db_path)
    cfg = AppConfig(
        root_dir=ROOT_DIR,
        cases_dir=ROOT_DIR / "cases" / "benchmarks",
        runs_dir=ROOT_DIR / "output" / "alx",
        project_db=db_path,
        exports_dir=tmp_path / "exports",
        ui_dist_dir=ROOT_DIR / "web" / "ui" / "dist",
        auto_bootstrap=False,
    )
    with TestClient(create_app(cfg)) as client:
        # P3.3 运行前输入硬门禁：先确认输入版本
        ok = client.post("/api/projects/bm_t4_bom_shortage/scenarios/BM_T4_Baseline/confirm")
        assert ok.status_code == 200, ok.text
        r_des = client.post(
            "/api/des/run",
            json={
                "project_id": "bm_t4_bom_shortage",
                "scenario_id": "BM_T4_Baseline",
                "config": {"n_replications": 1, "demand_cv": 0.0, "lead_time_cv": 0.0, "parallel_mode": "serial"},
                "persist_to_db": True,
            },
        )
        assert r_des.status_code == 200, r_des.text
        r_rev = client.post(
            "/api/governance/review",
            json={
                "project_id": "bm_t4_bom_shortage",
                "scenario_id": "BM_T4_Baseline",
                "run_id": r_des.json()["run_id"],
            },
        )
        assert r_rev.status_code == 200, r_rev.text
        pkt = r_rev.json()
        assert pkt["project_id"] == "bm_t4_bom_shortage"
        assert any(k["insight_id"] == "KN_BOM_KITTING" for k in pkt["knowledge_insights"])
        # T4 中 RM_FAST 与 RM_SLOW 均为单源供应商 -> 单源集中度必触发红线识别
        comp_map = {c["rule_id"]: c for c in pkt["compliance_checks"]}
        assert comp_map["COMP_SINGLE_SOURCE_SUPPLY"]["status"] == "CHALLENGE"
