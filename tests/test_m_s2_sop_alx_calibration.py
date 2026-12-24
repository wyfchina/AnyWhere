"""阶段 M-S2 单元测试：真实 ALX NO 结果解析、A/B 对账、代表周标定传导、月末滚动与 FastAPI S&OP 服务。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from engine.parsers import parse_alx_no_results, reconcile_sop_mode_a_vs_b
from engine.scenario_loader import load_case_scenario
from engine.sop import (
    SopRunConfig,
    apply_monthly_snapshot_to_sop,
    build_sop_data_package,
    run_representative_week_calibration,
    solve_sop_plan,
)
from engine.sop.contracts import InventorySnapshotRecord, OperationalSnapshot
from engine.storage import sync_case_to_db
from tests.test_m_s1_sop_18m import _build_hetero_sop_case
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"
REAL_ALX_NO_DIR = ROOT_DIR / "output" / "alx" / "sandbox_24w" / "outputs" / "no" / "consensus_18m"


def test_parse_real_alx_no_and_reconcile_mode_a_vs_b() -> None:
    """验证真实 ALX 3.4.3 NO 14 表汇总工作簿解析与模式 A/B 对账精度。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    mode_a = parse_alx_no_results(REAL_ALX_NO_DIR, bundle=bundle, iteration=1)

    assert len(mode_a.summary["parsed_tables"]) == 14
    assert mode_a.summary["horizon_months"] == 18
    assert mode_a.summary["fill_rate"] == 1.0
    assert mode_a.summary["revenue_cny"] > 50_000_000.0
    assert len(mode_a.warehouse_load_df) == 5 * 18
    assert len(mode_a.transport_load_df) == (2 * 3 + 3) * 18
    assert len(mode_a.to_heatmap_records()) > 0

    pkg = build_sop_data_package(bundle, horizon_months=18, demand_version="CONSENSUS")
    mode_b = solve_sop_plan(
        bundle,
        config=SopRunConfig(horizon_months=18, strategy="mip_optimal"),
        sop_package=pkg,
    )
    rec = reconcile_sop_mode_a_vs_b(mode_a, mode_b)
    diffs = rec["headline_diffs"]
    # 同源主数据下 A/B 18 个月总营收偏差极小 (< 1%)，且可变运营成本在可解释范围内对齐
    assert abs(diffs["revenue_diff_pct"]) < 1.0
    assert abs(diffs["fill_rate_diff"]) < 0.01
    assert len(rec["monthly_comparison"]) == 18
    assert len(rec["cost_comparison"]) == 5


def test_representative_week_calibration_propagation(tmp_path: Path) -> None:
    """验证代表周车间换型损耗与末端队列标定可定量传导至 18 个月 S&OP 模型。"""
    cdir = _build_hetero_sop_case(tmp_path)
    bundle = load_case_scenario(cdir, "baseline")
    # 注入跨 SKU 换型损耗与极重换型矩阵，验证标定后有效产能系数下降并影响 18 月成本
    heavy_cm = bundle.changeover_matrix.copy()
    heavy_cm["changeover_minutes"] = 480.0
    heavy_bundle = replace(bundle, changeover_matrix=heavy_cm)

    cal = run_representative_week_calibration(heavy_bundle, demand_version="CONSENSUS", horizon_months=18)
    sf_rep = cal["shopfloor_calibration"]
    lm_rep = cal["lastmile_calibration"]
    assert sf_rep["orders_count"] > 0
    assert lm_rep["total_routes"] > 0
    assert len(sf_rep["line_ratios"]) == len(heavy_bundle.production_lines)
    # 标定后的有效产能比均应落在合理物理区间 [0.35, 1.0]
    for lr in sf_rep["line_ratios"]:
        assert 0.35 <= lr["after_ratio"] <= 1.0

    # 将极重换型损耗人工设为较低有效产能时，确认 18 个月模型触发额外加班/增班或成本上升
    pkg_base = build_sop_data_package(heavy_bundle, horizon_months=18, demand_version="CONSENSUS")
    pkg_low = build_sop_data_package(heavy_bundle, horizon_months=18, demand_version="CONSENSUS")
    pkg_low.production_shift_tiers["calibrated_effective_cap_ratio"] = 0.65
    res_base = solve_sop_plan(heavy_bundle, SopRunConfig(strategy="mip_optimal"), sop_package=pkg_base)
    res_low = solve_sop_plan(heavy_bundle, SopRunConfig(strategy="mip_optimal"), sop_package=pkg_low)
    assert res_low.summary["total_cost_cny"] >= res_base.summary["total_cost_cny"]


def test_monthly_snapshot_rolling_sop(tmp_path: Path) -> None:
    """验证月末实态快照（低库存覆写 + 新基准月）正确滚动推动 S&OP 18 月规划。"""
    cdir = _build_hetero_sop_case(tmp_path)
    bundle = load_case_scenario(cdir, "baseline")
    snap = OperationalSnapshot(
        snapshot_id="SOP_M02_CLOSE",
        as_of=datetime(2027, 2, 1, 0, 0, 0),
        horizon_weeks=4,
        inventory=[InventorySnapshotRecord(site_id="HUB_CENT", sku_id="FG_PRO", on_hand_qty=20.0)],
    )
    r_bundle, r_pkg, meta = apply_monthly_snapshot_to_sop(bundle, snap, horizon_months=18)
    assert meta["overwritten_inventory_rows"] == 1
    assert r_pkg.periods_monthly[0].start_at.month == 2
    hub_init = float(
        r_bundle.inventory_policies.loc[
            (r_bundle.inventory_policies["facility_id"] == "HUB_CENT")
            & (r_bundle.inventory_policies["sku_id"] == "FG_PRO"),
            "initial_on_hand",
        ].iloc[0]
    )
    assert hub_init == 20.0
    res = solve_sop_plan(r_bundle, SopRunConfig(strategy="mip_optimal"), sop_package=r_pkg)
    assert res.solver_status in ("OPTIMAL", "FEASIBLE")


def test_fastapi_sop_endpoints_end_to_end(tmp_path: Path) -> None:
    """验证 FastAPI ``/api/sop/*`` 全部接口（meta/plan/calibrate/export-alx/reconcile-alx-no）闭环。"""
    db_path = tmp_path / "project.sqlite"
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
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
    app = create_app(cfg)
    with TestClient(app) as client:
        # 1. meta
        m_resp = client.get(
            f"/api/sop/meta?project_id={bundle.manifest.case_id}&scenario_id={bundle.scenario_id}"
        )
        assert m_resp.status_code == 200, m_resp.text
        m_data = m_resp.json()
        assert "CONSENSUS" in m_data["available_demand_versions"]
        assert any(s["path"] == "output/alx/sandbox_24w/outputs/no/consensus_18m" for s in m_data["available_alx_no_sources"])

        # P3.3 运行前输入硬门禁：先确认输入版本
        ok = client.post(
            f"/api/projects/{bundle.manifest.case_id}/scenarios/{bundle.scenario_id}/confirm"
        )
        assert ok.status_code == 200, ok.text

        # 2. plan (4 策略对比)
        p_resp = client.post(
            "/api/sop/plan",
            json={
                "project_id": bundle.manifest.case_id,
                "scenario_id": bundle.scenario_id,
                "compare_all": True,
                "strategy": "mip_optimal",
            },
        )
        assert p_resp.status_code == 200, p_resp.text
        p_data = p_resp.json()
        assert len(p_data["comparison_table"]) == 4
        assert len(p_data["active_result"]["heatmap"]) > 0

        # 3. calibrate
        c_resp = client.post(
            "/api/sop/calibrate",
            json={
                "project_id": bundle.manifest.case_id,
                "scenario_id": bundle.scenario_id,
            },
        )
        assert c_resp.status_code == 200, c_resp.text
        c_data = c_resp.json()
        assert len(c_data["calibrated_line_ratios"]) == 4

        # 4. export-alx (NO + download)
        e_resp = client.post(
            "/api/sop/export-alx",
            json={
                "project_id": bundle.manifest.case_id,
                "scenario_id": bundle.scenario_id,
                "export_type": "NO",
                "calibrated_line_ratios": c_data["calibrated_line_ratios"],
            },
        )
        assert e_resp.status_code == 200, e_resp.text
        dl_resp = client.get(e_resp.json()["download_url"])
        assert dl_resp.status_code == 200
        assert len(dl_resp.content) > 20_000

        # 5. reconcile-alx-no
        r_resp = client.post(
            "/api/sop/reconcile-alx-no",
            json={
                "project_id": bundle.manifest.case_id,
                "scenario_id": bundle.scenario_id,
                "no_path": "output/alx/sandbox_24w/outputs/no/consensus_18m",
            },
        )
        assert r_resp.status_code == 200, r_resp.text
        r_data = r_resp.json()
        assert len(r_data["mode_a"]["heatmap"]) > 0
        assert abs(r_data["reconciliation"]["headline_diffs"]["revenue_diff_pct"]) < 1.0
