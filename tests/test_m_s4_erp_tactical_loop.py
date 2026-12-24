"""阶段 S4 第一阶段 ERP 联动季度/月度战术规划闭环端到端测试（零案例硬编码）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from engine.erp import (
    FileErpDropConnector,
    SqlErpReadOnlyConnector,
    export_sop_plan_for_erp_review,
    run_erp_circuit_breaker,
    sync_bundle_to_gate_snapshot_dict,
)
from engine.scenario_loader import load_case_scenario
from engine.sop import (
    FirmWorkOrderLock,
    MonthlyActualRecord,
    SopRunConfig,
    build_sop_data_package,
    evaluate_plan_vs_actual,
    solve_sop_plan,
)
from engine.storage import sync_case_to_db
from tests.test_m_s1_sop_18m import _build_hetero_sop_case
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def test_sql_and_file_erp_connectors_plus_circuit_breaker(tmp_path: Path) -> None:
    """验证 SQLite/CSV 只读 ERP 抽数、防写保护及 6 项脏数据熔断门禁（基于异构案例）。"""
    cdir = _build_hetero_sop_case(tmp_path / "case")
    bundle = load_case_scenario(cdir, "baseline")

    # 1. 构建临时 ERP 只读 SQLite 镜像库并写入合法数据
    db_path = tmp_path / "erp_mirror.sqlite"
    conn = sqlite3.connect(db_path)
    pd.DataFrame(
        [
            {"site_id": "FAC_EAST", "sku_id": "RM_CORE", "on_hand_qty": 800.0, "reserved_qty": 50.0},
            {"site_id": "HUB_CENT", "sku_id": "FG_PRO", "on_hand_qty": 220.0, "reserved_qty": 10.0},
        ]
    ).to_sql("erp_inventory", conn, index=False, if_exists="replace")
    pd.DataFrame(
        [
            {
                "shipment_id": "STO_101",
                "origin_site_id": "FAC_EAST",
                "dest_site_id": "HUB_CENT",
                "sku_id": "FG_PRO",
                "qty": 60.0,
                "eta_at": "2027-01-10T10:00:00",
            }
        ]
    ).to_sql("erp_in_transit", conn, index=False, if_exists="replace")
    pd.DataFrame(
        [
            {
                "wo_id": "WO_901",
                "factory_id": "FAC_EAST",
                "line_id": "L_EAST_1",
                "sku_id": "FG_PRO",
                "period_id": "M01",
                "firm_qty": 120.0,
                "expected_finish_at": "2027-01-15T18:00:00",
            }
        ]
    ).to_sql("erp_firm_work_orders", conn, index=False, if_exists="replace")
    conn.close()

    sql_conn = SqlErpReadOnlyConnector(f"sqlite:///{db_path.as_posix()}")
    sync_ok = sql_conn.pull_sync_bundle(as_of="2027-01-01T00:00:00")
    assert sync_ok.snapshot is not None
    assert len(sync_ok.raw_inventory) == 2
    assert len(sync_ok.firm_work_orders) == 1

    rep_ok = run_erp_circuit_breaker(
        bundle,
        snapshot=sync_bundle_to_gate_snapshot_dict(sync_ok),
        firm_work_orders=sync_ok.firm_work_orders,
    )
    assert rep_ok.passed is True
    assert rep_ok.hard_block_count == 0

    # 安全红线：拦截非 SELECT 写入查询
    bad_sql_conn = SqlErpReadOnlyConnector(
        f"sqlite:///{db_path.as_posix()}",
        table_queries={"inventory": "DELETE FROM erp_inventory"},
    )
    with pytest.raises(ValueError, match="安全红线"):
        bad_sql_conn.pull_sync_bundle()

    # 2. CSV 落地目录导入脏数据（孤儿站点 + 负库存 + 倒挂锁定量 + 超限工单）应全部被熔断
    drop_dir = tmp_path / "erp_drop"
    drop_dir.mkdir()
    pd.DataFrame(
        [
            {"site_id": "UNKNOWN_DC", "sku_id": "FG_PRO", "on_hand_qty": -15.0, "reserved_qty": 0.0},
        ]
    ).to_csv(drop_dir / "erp_inventory.csv", index=False)
    pd.DataFrame(
        [
            {"line_id": "L_EAST_1", "sku_id": "FG_PRO", "period_id": "M01", "firm_qty": 999999.0},
        ]
    ).to_csv(drop_dir / "erp_firm_work_orders.csv", index=False)

    file_conn = FileErpDropConnector(drop_dir)
    sync_bad = file_conn.pull_sync_bundle(as_of="2027-01-01T00:00:00")
    bad_dem = pd.DataFrame(
        [
            {
                "period_id": "M01",
                "customer_or_region_id": "CUST_WEST",
                "sku_id": "FG_PRO",
                "forecast_qty": 100.0,
                "locked_qty": 150.0,
                "unit_selling_price_cny": -5.0,
            }
        ]
    )
    rep_bad = run_erp_circuit_breaker(
        bundle,
        snapshot=sync_bundle_to_gate_snapshot_dict(sync_bad),
        firm_work_orders=sync_bad.firm_work_orders,
        monthly_demand_df=bad_dem,
    )
    assert rep_bad.passed is False
    rule_ids = {v.rule_id for v in rep_bad.violations if v.severity == "HARD_BLOCK"}
    assert "ERP_ORPHAN_FK" in rule_ids
    assert "ERP_NEGATIVE_OR_NAN" in rule_ids
    assert "ERP_FIRM_WO_EXCEEDS_MAX_CAP" in rule_ids
    assert "ERP_LOCKED_EXCEEDS_FORECAST" in rule_ids
    assert "ERP_INVALID_PRICE" in rule_ids


def test_frozen_zone_anti_churn_and_infeasible_chinese_diagnostics(tmp_path: Path) -> None:
    """验证冻结期锁死、防抖动显著降低滚动改排率，以及硬冲突不崩溃并输出中文诊断。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")

    # 1. 上期批准基线（CONSENSUS）
    res_prev = solve_sop_plan(
        bundle,
        config=SopRunConfig(horizon_months=18, demand_version="CONSENSUS", strategy="mip_optimal"),
    )
    prev_base = res_prev.to_previous_baseline("CONSENSUS_M00")

    # 2. 下期需求切为 UPSIDE_15：无冻结无防抖 vs 冻结前2月 + 强防抖惩罚
    pkg_up = build_sop_data_package(bundle, horizon_months=18, demand_version="UPSIDE_15")
    res_free = solve_sop_plan(
        bundle,
        config=SopRunConfig(
            horizon_months=18,
            demand_version="UPSIDE_15",
            strategy="mip_optimal",
            previous_plan_baseline=prev_base,
            frozen_months=0,
            churn_penalty_cny_per_unit=0.0,
        ),
        sop_package=pkg_up,
    )
    res_stable = solve_sop_plan(
        bundle,
        config=SopRunConfig(
            horizon_months=18,
            demand_version="UPSIDE_15",
            strategy="mip_optimal",
            previous_plan_baseline=prev_base,
            frozen_months=2,
            slushy_months=3,
            churn_penalty_cny_per_unit=80.0,
        ),
        sop_package=pkg_up,
    )
    assert res_stable.stability_metrics["frozen_lock_adherence_pct"] >= 99.5
    assert res_stable.stability_metrics["prod_churn_qty"] <= res_free.stability_metrics["prod_churn_qty"]

    # 3. 人为注入超过产线极限工时的锁定工单：不应报 INFEASIBLE 崩溃，而应精准产出中文诊断
    cdir = _build_hetero_sop_case(tmp_path / "hetero_diag")
    h_bundle = load_case_scenario(cdir, "baseline")
    res_diag = solve_sop_plan(
        h_bundle,
        config=SopRunConfig(
            horizon_months=18,
            demand_version="CONSENSUS",
            strategy="mip_optimal",
            firm_work_orders=[
                FirmWorkOrderLock(line_id="L_EAST_1", sku_id="FG_PRO", period_id="M01", firm_qty=80000.0)
            ],
        ),
    )
    assert res_diag.solver_status in ("OPTIMAL", "FEASIBLE")
    assert res_diag.summary["has_hard_conflicts"] is True
    cats = {d["category"] for d in res_diag.diagnostics}
    assert cats & {"LINE_CAPACITY_BREACH", "FIRM_WO_UNFULFILLED"}
    breach = [
        d for d in res_diag.diagnostics if d["category"] in ("LINE_CAPACITY_BREACH", "FIRM_WO_UNFULFILLED")
    ][0]
    assert "L_EAST_1" in breach["entity_id"]
    assert breach["period_id"] == "M01"
    assert breach["shortfall_value"] > 0.0


def test_plan_vs_actual_export_and_fastapi_s4_endpoints(tmp_path: Path) -> None:
    """验证 Plan vs Actual 偏差归因、人工复核导出包及 FastAPI 新增 /api/sop/* 端点。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    res = solve_sop_plan(bundle, SopRunConfig(horizon_months=18, strategy="mip_optimal"))

    # 1. 导出人工复核包
    exp_paths = export_sop_plan_for_erp_review(res, tmp_path / "erp_out")
    assert exp_paths["planned_production_csv"].is_file()
    assert exp_paths["stock_transfers_csv"].is_file()
    assert exp_paths["transport_capacity_csv"].is_file()
    assert exp_paths["review_workbook_xlsx"].is_file()

    # 2. Plan vs Actual：构造 M01/M02 产线达产偏低与需求偏高实绩
    m1_prod = res.plan_production_df[res.plan_production_df["period_id"] == "M01"]
    line_act = {}
    for lid, grp in m1_prod.groupby("line_id"):
        line_act[str(lid)] = float(grp["planned_qty"].sum()) * (0.80 if str(lid) == "LINE_SZ_2" else 0.98)
    m1_pnl = res.monthly_pnl_df[res.monthly_pnl_df["period_id"] == "M01"].iloc[0]

    pva = evaluate_plan_vs_actual(
        res,
        [
            MonthlyActualRecord(
                period_id="M01",
                demand_actual_qty=float(m1_pnl["demand_qty"]) * 1.12,
                delivered_actual_qty=float(m1_pnl["delivered_qty"]),
                production_actual_by_line=line_act,
                freight_actual_cny=float(res.cost_breakdown_cny["contract_transport_cny"]) / 18.0 * 1.20,
            )
        ],
    )
    assert pva.headline_kpis["demand_bias_pct"] > 5.0
    assert "LINE_SZ_2" in pva.next_cycle_calibration_hints["suggested_calibrated_line_ratios"]

    # 3. FastAPI 新增端到端校验
    db_path = tmp_path / "project.sqlite"
    sync_case_to_db(SANDBOX_CASE, db_path, ["baseline"])
    cfg = AppConfig(
        root_dir=ROOT_DIR,
        project_db=db_path,
        cases_dir=ROOT_DIR / "cases",
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "no_ui",
        auto_bootstrap=False,
    )
    with TestClient(create_app(cfg)) as client:
        chk = client.post(
            "/api/sop/erp-check",
            json={"project_id": bundle.manifest.case_id, "scenario_id": bundle.scenario_id},
        )
        assert chk.status_code == 200, chk.text
        assert chk.json()["report"]["passed"] is True

        # P3.3 运行前输入硬门禁：先确认输入版本
        ok = client.post(
            f"/api/projects/{bundle.manifest.case_id}/scenarios/{bundle.scenario_id}/confirm"
        )
        assert ok.status_code == 200, ok.text

        exp = client.post(
            "/api/sop/export-erp-review",
            json={"project_id": bundle.manifest.case_id, "scenario_id": bundle.scenario_id},
        )
        assert exp.status_code == 200, exp.text
        dl = client.get(exp.json()["download_url"])
        assert dl.status_code == 200 and len(dl.content) > 5_000

        rep = client.post(
            "/api/sop/plan-vs-actual",
            json={"project_id": bundle.manifest.case_id, "scenario_id": bundle.scenario_id, "simulate_actuals": True},
        )
        assert rep.status_code == 200, rep.text
        assert len(rep.json()["report"]["monthly_variance"]) == 3
