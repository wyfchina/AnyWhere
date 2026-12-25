"""工作包 2：多求解器适配（Gurobi / CPLEX / OR-Tools HiGHS·CBC）与严格不可行 IIS 中文诊断验证。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from engine.scenario_loader import load_case_scenario
from engine.sop import (
    FirmWorkOrderLock,
    SopRunConfig,
    SupplierMoqHook,
    build_sop_data_package,
    diagnose_sop_infeasibility,
    probe_available_solvers,
    solve_sop_plan,
)
from engine.storage import sync_case_to_db
from tests.test_blackbox_invariants import _build_micro_3node_2period_bundle
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def test_probe_available_solvers_and_cross_solver_equivalence(tmp_path: Path) -> None:
    """校验求解器探针及 Gurobi / HiGHS / CBC 在解析手算案例与沙盘案例上的最优解一致性。"""
    solvers = probe_available_solvers(force_refresh=True)
    by_id = {s["id"]: s for s in solvers}
    assert by_id["GUROBI"]["available"] is True
    assert by_id["HIGHS"]["available"] is True
    assert by_id["CBC"]["available"] is True
    assert "CPLEX" not in by_id

    # 1. 3节点×2周期手算精确解跨求解器核验
    #    legacy 口径解析最优 19,640.00 元；NO 口径 19,397.26 元，差额 -242.74 元已闭合：
    #      采购 -240.00（取消 legacy 在 supply_edges.unit_cost_cny 之上叠加的 1.5 元/件入厂物流附加，160 件）
    #      持货 -2.74（持货天数基数 360 → 365，200.00 × 360/365 = 197.26）
    #    登记见 docs/evidence/phase2/no-cutover/2.5c-s3-diff-list.md（2026-12-26 拍板 B1/B3）。
    cf_bundle, cf_pkg = _build_micro_3node_2period_bundle(tmp_path / "cf_case")
    for backend in ("GUROBI", "HIGHS", "CBC"):
        res = solve_sop_plan(
            cf_bundle,
            config=SopRunConfig(
                horizon_months=2,
                granularity="monthly_18",
                demand_version="CONSENSUS",
                strategy="mip_optimal",
                solver_preference=backend,
            ),
            sop_package=cf_pkg,
        )
        assert res.solver_name == backend
        assert res.solver_status == "OPTIMAL"
        assert abs(res.summary["total_cost_cny"] - 19397.26) <= 0.1
        assert abs(res.summary["fill_rate"] - 1.0) <= 1e-6

    # 2. sandbox_24w 18个月 MIP 全网案例跨求解器核验
    sb_bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    sb_pkg = build_sop_data_package(sb_bundle, horizon_months=18, demand_version="CONSENSUS")
    costs: dict[str, float] = {}
    fills: dict[str, float] = {}
    for backend in ("GUROBI", "HIGHS", "CBC"):
        res = solve_sop_plan(
            sb_bundle,
            config=SopRunConfig(
                horizon_months=18,
                granularity="monthly_18",
                demand_version="CONSENSUS",
                strategy="mip_optimal",
                solver_preference=backend,
            ),
            sop_package=sb_pkg,
        )
        assert res.solver_name == backend
        assert res.solver_status in ("OPTIMAL", "FEASIBLE")
        costs[backend] = float(res.summary["total_cost_cny"])
        fills[backend] = float(res.summary["fill_rate"])

    assert abs(costs["GUROBI"] - costs["HIGHS"]) <= 5.0
    assert abs(costs["GUROBI"] - costs["CBC"]) <= 5.0
    assert abs(fills["GUROBI"] - fills["HIGHS"]) <= 1e-4
    assert abs(fills["GUROBI"] - fills["CBC"]) <= 1e-4


def _make_share_conflict_bundle(tmp_path: Path):
    bundle, pkg = _build_micro_3node_2period_bundle(tmp_path / "share_conflict")
    sup1 = bundle.supply_edges.copy()
    sup1["min_share_pct"] = 0.7
    sup2 = sup1.copy()
    sup2["edge_id"] = "SE_SUP2_" + sup2["factory_id"].astype(str)
    sup2["supplier_id"] = "SUP_B"
    sup2["role"] = "BACKUP"
    sup2["priority_rank"] = 2
    sup_row = bundle.sites[bundle.sites["site_id"] == "SUP_A"].copy()
    sup_row["site_id"] = "SUP_B"
    sup_row["site_name"] = "二号供应商"
    bundle.sites = pd.concat([bundle.sites, sup_row], ignore_index=True)
    bundle.supply_edges = pd.concat([sup1, sup2], ignore_index=True)
    return bundle, pkg


def test_gurobi_native_iis_chinese_diagnostics(tmp_path: Path) -> None:
    """验证 Gurobi 原生 IIS 对锁单超产能、份额超100%、刚性策略全额履约 3 类硬冲突的中文定位。"""
    sb_bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    pkg = build_sop_data_package(sb_bundle, horizon_months=6, demand_version="CONSENSUS")

    # 1. 硬锁定工单远超产线极限可用工时
    res_firm = solve_sop_plan(
        sb_bundle,
        config=SopRunConfig(
            horizon_months=6,
            demand_version="CONSENSUS",
            strategy="baseline_rigid",
            solver_preference="GUROBI",
            strict_hard_constraints=True,
            firm_work_orders=[
                FirmWorkOrderLock(
                    line_id="LINE_SZ_1",
                    sku_id="SKU_A1",
                    period_id="M01",
                    firm_qty=999_999.0,
                    hard_lock=True,
                )
            ],
        ),
        sop_package=pkg,
    )
    assert res_firm.solver_status == "INFEASIBLE"
    assert res_firm.iis_report is not None
    assert res_firm.iis_report["has_iis"] is True
    assert res_firm.iis_report["method"] == "GUROBI_NATIVE_IIS"
    assert any(
        c in res_firm.iis_report["root_cause_categories"]
        for c in ("FIRM_WORK_ORDER", "LINE_CAPACITY")
    )

    # 2. 两家供应商最小份额各设 70%（总和 140% > 100%）且强制全额履约
    share_bundle, share_pkg = _make_share_conflict_bundle(tmp_path)
    res_share = diagnose_sop_infeasibility(
        share_bundle,
        config=SopRunConfig(
            horizon_months=2,
            demand_version="CONSENSUS",
            strategy="mip_optimal",
            solver_preference="GUROBI",
            require_full_demand_fulfillment=True,
        ),
        sop_package=share_pkg,
    )
    assert res_share["feasible"] is False
    assert res_share["iis_report"]["method"] == "GUROBI_NATIVE_IIS"
    assert "SUPPLIER_SHARE" in res_share["iis_report"]["root_cause_categories"]

    # 3. 沙盘基准刚性策略 + 要求 100% 履约
    res_rigid = diagnose_sop_infeasibility(
        sb_bundle,
        config=SopRunConfig(
            horizon_months=6,
            demand_version="CONSENSUS",
            strategy="baseline_rigid",
            solver_preference="GUROBI",
            require_full_demand_fulfillment=True,
        ),
        sop_package=pkg,
    )
    assert res_rigid["feasible"] is False
    assert res_rigid["iis_report"]["method"] == "GUROBI_NATIVE_IIS"
    assert res_rigid["iis_report"]["member_count"] >= 2
    assert len(res_rigid["iis_report"]["suggested_actions_zh"]) >= 1


def test_open_source_farkas_deletion_iis_fallback(tmp_path: Path) -> None:
    """验证无商业求解器时 HiGHS / CBC 均可通过弹性 Farkas + 删减过滤精确定位中文 IIS。"""
    sb_bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    pkg = build_sop_data_package(sb_bundle, horizon_months=6, demand_version="CONSENSUS")
    share_bundle, share_pkg = _make_share_conflict_bundle(tmp_path)

    for backend in ("HIGHS", "CBC"):
        res_firm = solve_sop_plan(
            sb_bundle,
            config=SopRunConfig(
                horizon_months=6,
                demand_version="CONSENSUS",
                strategy="baseline_rigid",
                solver_preference=backend,
                strict_hard_constraints=True,
                firm_work_orders=[
                    FirmWorkOrderLock(
                        line_id="LINE_SZ_1",
                        sku_id="SKU_A1",
                        period_id="M01",
                        firm_qty=999_999.0,
                        hard_lock=True,
                    )
                ],
            ),
            sop_package=pkg,
        )
        assert res_firm.solver_status == "INFEASIBLE"
        assert res_firm.iis_report is not None
        assert res_firm.iis_report["has_iis"] is True
        assert res_firm.iis_report["method"] == "ELASTIC_DELETION_IIS"
        assert res_firm.iis_report["elapsed_seconds"] < 5.0
        assert any(
            c in res_firm.iis_report["root_cause_categories"]
            for c in ("FIRM_WORK_ORDER", "LINE_CAPACITY")
        )

        res_share = diagnose_sop_infeasibility(
            share_bundle,
            config=SopRunConfig(
                horizon_months=2,
                demand_version="CONSENSUS",
                strategy="mip_optimal",
                solver_preference=backend,
                require_full_demand_fulfillment=True,
            ),
            sop_package=share_pkg,
        )
        assert res_share["feasible"] is False
        assert res_share["iis_report"]["method"] == "ELASTIC_DELETION_IIS"
        assert "SUPPLIER_SHARE" in res_share["iis_report"]["root_cause_categories"]


def test_hook_moq_infeasibility_iis(tmp_path: Path) -> None:
    """验证外挂 MOQ 整型约束大于供应商月供能上限导致的纯整性冲突在 Gurobi 与 HiGHS 下均可溯源。"""
    bundle, pkg = _build_micro_3node_2period_bundle(tmp_path / "moq_conflict")
    bundle.supply_edges["min_order_qty"] = 500.0
    bundle.supply_edges["max_monthly_capacity_qty"] = 100.0

    for backend in ("GUROBI", "HIGHS"):
        diag = diagnose_sop_infeasibility(
            bundle,
            config=SopRunConfig(
                horizon_months=2,
                demand_version="CONSENSUS",
                strategy="mip_optimal",
                solver_preference=backend,
                require_full_demand_fulfillment=True,
            ),
            sop_package=pkg,
            constraint_hooks=[SupplierMoqHook()],
        )
        assert diag["feasible"] is False
        assert diag["iis_report"] is not None
        assert diag["iis_report"]["has_iis"] is True
        assert any(
            c in diag["iis_report"]["root_cause_categories"]
            for c in ("SUPPLIER_MOQ", "SUPPLIER_CAPACITY")
        )


def test_sop_api_solver_selection_and_diagnose_iis(tmp_path: Path) -> None:
    """验证 FastAPI /api/sop/meta、/plan（指定求解器）与 /diagnose-iis 端到端接口。"""
    db_path = tmp_path / "project.sqlite"
    sync_case_to_db(SANDBOX_CASE, db_path, scenario_names=["baseline"])

    cfg = AppConfig(
        root_dir=ROOT_DIR,
        cases_dir=ROOT_DIR / "cases",
        project_db=db_path,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=ROOT_DIR / "web" / "ui" / "dist",
        auto_bootstrap=False,
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        meta_resp = client.get(
            "/api/sop/meta",
            params={"project_id": "sandbox_24w", "scenario_id": "Anylo_Sandbox_24W_SIM"},
        )
        assert meta_resp.status_code == 200
        meta = meta_resp.json()
        assert meta["default_solver"] == "AUTO"
        solvers_by_id = {s["id"]: s for s in meta["available_solvers"]}
        assert {"GUROBI", "HIGHS", "CBC"}.issubset(solvers_by_id.keys())
        assert "CPLEX" not in solvers_by_id
        assert solvers_by_id["GUROBI"]["available"] is True

        # P3.3 运行前输入硬门禁：先确认输入版本
        ok = client.post("/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/confirm")
        assert ok.status_code == 200, ok.text

        g_resp = client.post(
            "/api/sop/plan",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "horizon_months": 6,
                "strategy": "mip_optimal",
                "compare_all": False,
                "solver_preference": "GUROBI",
            },
        )
        h_resp = client.post(
            "/api/sop/plan",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "horizon_months": 6,
                "strategy": "mip_optimal",
                "compare_all": False,
                "solver_preference": "HIGHS",
            },
        )
        assert g_resp.status_code == 200 and h_resp.status_code == 200
        g_sum = g_resp.json()["summary"]
        h_sum = h_resp.json()["summary"]
        assert g_sum["solver_name"] == "GUROBI"
        assert h_sum["solver_name"] == "HIGHS"
        assert abs(g_sum["total_cost_cny"] - h_sum["total_cost_cny"]) <= 5.0

        iis_bad = client.post(
            "/api/sop/diagnose-iis",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "horizon_months": 6,
                "strategy": "baseline_rigid",
                "solver_preference": "GUROBI",
                "require_full_demand_fulfillment": True,
            },
        )
        assert iis_bad.status_code == 200
        bad_body = iis_bad.json()
        assert bad_body["feasible"] is False
        assert bad_body["iis_report"]["has_iis"] is True
        assert len(bad_body["iis_report"]["members"]) >= 2

        iis_ok = client.post(
            "/api/sop/diagnose-iis",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "horizon_months": 6,
                "strategy": "mip_optimal",
                "solver_preference": "GUROBI",
                "require_full_demand_fulfillment": False,
            },
        )
        assert iis_ok.status_code == 200
        assert iis_ok.json()["feasible"] is True
