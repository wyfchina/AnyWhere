"""阶段 4 M4.1 扩展解析器、通用多维对比、FastAPI 服务与零硬编码单元测试。"""

from __future__ import annotations

import io
import shutil
import time
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from engine.parsers.alx_results import parse_alx_results_dir
from engine.reconcile import compare_run_snapshots
from engine.sop.fast_loop import run_fast_loop
from engine.storage.repository import load_bundle_from_db, save_fast_loop_run_to_db
from web.api.config import AppConfig
from web.api.main import create_app

ROOT = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT / "cases" / "examples" / "sandbox_24w"
RUNS_DIR = ROOT / "output" / "alx" / "sandbox_24w" / "outputs" / "sim"


@pytest.mark.skipif(not RUNS_DIR.is_dir(), reason="未检测到 output/scenarios/runs 实跑目录")
def test_alx_extended_parser_real_runs() -> None:
    base_m = parse_alx_results_dir(RUNS_DIR / "base", "base")
    shock_m = parse_alx_results_dir(RUNS_DIR / "shock", "shock")
    miti_m = parse_alx_results_dir(RUNS_DIR / "mitigation", "mitigation")

    assert "pnl" in base_m.capabilities
    assert "shopfloor_lines" in base_m.capabilities
    assert "bullwhip" not in base_m.capabilities
    assert "safety_stock" not in base_m.capabilities

    assert "safety_stock" in shock_m.capabilities
    assert "lead_time" in shock_m.capabilities
    assert "fulfillment" in shock_m.capabilities
    assert "shipments" in shock_m.capabilities
    assert "orders" in shock_m.capabilities

    assert "replication_financials" in miti_m.capabilities
    assert "profit" in miti_m.replication_bands
    assert miti_m.shipments_summary is not None
    # 校验 Milk Runs 与 装运表 未因同名重表被重复累加（mitigation 共 3 条 Milk Run / 6 笔 Shipments）
    assert miti_m.shipments_summary["milk_runs_count"] >= 3
    assert miti_m.shipments_summary["shipments_count"] >= 5
    assert miti_m.shipments_summary["total_distance_km"] < 400.0
    assert len(miti_m.changeover_matrix_stats) >= 1


@pytest.mark.skipif(not RUNS_DIR.is_dir(), reason="未检测到 output/scenarios/runs 实跑目录")
def test_compare_run_snapshots_union_intersection_pareto() -> None:
    base_m = parse_alx_results_dir(RUNS_DIR / "base", "base")
    shock_m = parse_alx_results_dir(RUNS_DIR / "shock", "shock")
    miti_m = parse_alx_results_dir(RUNS_DIR / "mitigation", "mitigation")

    def _to_snap(rid: str, m) -> dict:
        return {
            "run_id": rid,
            "scenario_id": m.scenario_id,
            "backend": "ALX_SIM",
            "scope": "coupled",
            "native_currency": "USD",
            "capabilities": m.capabilities,
            "summary": {
                "pnl": m.pnl,
                "total_cost": m.total_cost,
                "line_stats": m.line_stats,
                "service_level_summary": m.service_level_summary,
                "inventory_summary": m.inventory_summary,
                "safety_stock_summary": m.safety_stock_summary,
                "lead_time_summary": m.lead_time_summary,
                "fulfillment_summary": m.fulfillment_summary,
                "shipments_summary": m.shipments_summary,
                "orders_summary": m.orders_summary,
                "bullwhip_summary": m.bullwhip_summary,
                "events_triggered_count": m.events_triggered_count,
                "recovery_summary": m.recovery_summary,
                "changeover_total_hours": m.changeover_total_hours,
                "changeover_total_cost": m.changeover_total_cost,
                "total_produced_qty": m.total_produced_qty,
                "total_processing_hours": m.total_processing_hours,
                "production_orders_completed": m.production_orders_completed,
                "production_orders_pending": m.production_orders_pending,
                "backlog_orders_count": m.backlog_orders_count,
                "max_backlog_hours": m.max_backlog_hours,
                "capabilities": m.capabilities,
            },
        }

    snaps = [_to_snap("R_BASE", base_m), _to_snap("R_SHOCK", shock_m), _to_snap("R_MITI", miti_m)]
    union_usd = compare_run_snapshots(snaps, benchmark_run_id="R_BASE", mode="union", scope="all", currency="USD")
    inter_usd = compare_run_snapshots(snaps, benchmark_run_id="R_BASE", mode="intersection", scope="all", currency="USD")
    shop_only = compare_run_snapshots(snaps, benchmark_run_id="R_BASE", mode="union", scope="shopfloor", currency="USD")
    union_cny = compare_run_snapshots(snaps, benchmark_run_id="R_BASE", mode="union", scope="all", currency="CNY", cny_per_usd=7.2)

    assert len(union_usd["rows"]) > len(inter_usd["rows"])
    assert all(r["group"] == "shopfloor" for r in shop_only["rows"])

    # base 未导出 safety_stock，在并集模式中必须显式标记 NOT_EXPORTED 且值为 None（禁止补 0）
    ss_row = next(r for r in union_usd["rows"] if r["metric_key"] == "safety_stock_mean")
    assert ss_row["cells"]["R_BASE"]["status"] == "NOT_EXPORTED"
    assert ss_row["cells"]["R_BASE"]["value"] is None
    assert ss_row["cells"]["R_SHOCK"]["status"] == "AVAILABLE"
    assert all(r["cells"][sid]["status"] == "AVAILABLE" for r in inter_usd["rows"] for sid in ("R_BASE", "R_SHOCK", "R_MITI"))

    # 验证货币换算一致性
    tc_usd = next(r for r in union_usd["rows"] if r["metric_key"] == "total_cost")
    tc_cny = next(r for r in union_cny["rows"] if r["metric_key"] == "total_cost")
    assert tc_cny["cells"]["R_BASE"]["value"] == pytest.approx(tc_usd["cells"]["R_BASE"]["value"] * 7.2, rel=1e-3)

    # N=10 方案帕累托前沿验证
    many = []
    for idx in range(10):
        many.append(
            {
                "run_id": f"R_{idx}",
                "scenario_id": f"scen_{idx}",
                "backend": "L1_FAST",
                "native_currency": "CNY",
                "capabilities": ["pnl", "service_level", "shopfloor_lines"],
                "summary": {
                    "total_cost_cny": 1000.0 + idx * 100.0,
                    "otif_ratio": 0.80 + (0.02 * idx if idx % 2 == 0 else -0.05),
                    "changeover_hours": 50.0 - idx * 2.0,
                    "total_produced_qty": 1000.0 + idx * 50.0,
                },
            }
        )
    res_many = compare_run_snapshots(many, mode="intersection", currency="CNY")
    assert "R_0" in res_many["pareto_frontier"]["cost_vs_service"]
    assert "R_9" in res_many["pareto_frontier"]["changeover_vs_output"]


def test_fastapi_end_to_end_workbench_flow(tmp_path: Path) -> None:
    cases_dir = tmp_path / "cases"
    shutil.copytree(SANDBOX_CASE, cases_dir / "sandbox_24w")
    runs_dir = tmp_path / "runs"
    if RUNS_DIR.is_dir():
        shutil.copytree(RUNS_DIR, runs_dir)
    else:
        runs_dir.mkdir(parents=True, exist_ok=True)

    cfg = AppConfig(
        root_dir=ROOT,
        project_db=tmp_path / "project.sqlite",
        cases_dir=cases_dir,
        runs_dir=runs_dir,
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "no_ui",
        auto_bootstrap=True,
    )

    with TestClient(create_app(cfg)) as client:
        assert client.get("/api/health").status_code == 200

        projs = client.get("/api/projects").json()["projects"]
        assert len(projs) == 1
        pid = projs[0]["project_id"]

        scens = client.get(f"/api/projects/{pid}/scenarios").json()["scenarios"]
        assert len(scens) >= 3
        base_sid = scens[0]["scenario_id"]

        runs = client.get(f"/api/runs?project_id={pid}").json()["runs"]
        if RUNS_DIR.is_dir():
            assert len(runs) == 3
            rids = [r["run_id"] for r in runs]
            comp_resp = client.post(
                "/api/runs/compare",
                json={"run_ids": rids, "benchmark_run_id": rids[0], "mode": "union", "scope": "all", "currency": "USD"},
            )
            assert comp_resp.status_code == 200
            comp_data = comp_resp.json()
            assert len(comp_data["runs"]) == 3
            assert len(comp_data["rows"]) >= 10

            sf_resp = client.get(f"/api/analytics/shopfloor?run_ids={','.join(rids)}")
            assert sf_resp.status_code == 200
            assert len(sf_resp.json()["runs"]) == 3

            ts_resp = client.get(f"/api/analytics/timeseries?run_ids={','.join(rids)}")
            assert ts_resp.status_code == 200
            assert "elt_service_level" in ts_resp.json()["metrics_available"]

        # 1. GIS 服务区（4h/8h/12h/16h）
        gis_resp = client.get(f"/api/analytics/gis?project_id={pid}&scenario_id={base_sid}")
        assert gis_resp.status_code == 200
        gis = gis_resp.json()
        assert len(gis["sites"]) == 30
        assert [b["hours"] for b in gis["service_areas"]] == [4.0, 8.0, 12.0, 16.0]

        # 2. 派生新变体情景
        drv_resp = client.post(
            f"/api/projects/{pid}/scenarios/derive",
            json={
                "scenario_id": "Web_Derived_Variant",
                "description": "UI derived test",
                "parent_scenario_id": base_sid,
                "changeover_time_multiplier": 0.85,
            },
        )
        assert drv_resp.status_code == 200
        assert (cases_dir / "sandbox_24w" / "scenarios" / "web_derived_variant.yaml").is_file()

        # P3.3 运行前输入硬门禁：先确认输入版本（供后续标定上传等运行入口使用）
        ok = client.post(f"/api/projects/{pid}/scenarios/{base_sid}/confirm")
        assert ok.status_code == 200, ok.text

        # 3. Phase 1 起快循环 API 入口已下线；保留的 engine/sop/fast_loop 仅供标定与蒙特卡洛复用，
        #    这里直接落库一次运行，用于回归四段式归因下钻 + 运营碳排 + 双引擎对账
        fl_bundle = load_bundle_from_db(cfg.project_db, pid, base_sid)
        fl_res = run_fast_loop(
            fl_bundle,
            max_iters=2,
            seed=42,
            validate_contracts=True,
            max_vrp_seconds_per_wave=1,
        )
        fast_rid = save_fast_loop_run_to_db(cfg.project_db, pid, base_sid, fl_res, backend="L1_FAST")

        traces_resp = client.get(f"/api/analytics/traces?run_id={fast_rid}&limit=10")
        assert traces_resp.status_code == 200
        traces_data = traces_resp.json()
        assert traces_data["total"] > 0
        first_tid = traces_data["items"][0]["trace_id"]

        chain_resp = client.get(f"/api/analytics/traces/{fast_rid}/{first_tid}")
        assert chain_resp.status_code == 200
        assert len(chain_resp.json()["chain"]) == 4

        ops_resp = client.get(f"/api/analytics/operations?run_id={fast_rid}")
        assert ops_resp.status_code == 200
        assert ops_resp.json()["co2_total_kg"] > 0

        if RUNS_DIR.is_dir():
            alx_rid = runs[0]["run_id"]
            rec_resp = client.get(
                f"/api/analytics/reconcile-engines?project_id={pid}&fast_run_id={fast_rid}&alx_run_id={alx_rid}"
            )
            assert rec_resp.status_code == 200
            assert len(rec_resp.json()["items"]) == 6

            # 4. 导出 HTML 简报与多 Sheet Excel 核对包
            html_rep = client.post(
                "/api/reports/export",
                json={"run_ids": [alx_rid, fast_rid], "mode": "union", "currency": "USD", "fmt": "html"},
            )
            assert html_rep.status_code == 200
            assert "Anylo 多方案跨层对比简报" in html_rep.text

            xlsx_rep = client.post(
                "/api/reports/export",
                json={"run_ids": [alx_rid, fast_rid], "mode": "union", "currency": "USD", "fmt": "xlsx"},
            )
            assert xlsx_rep.status_code == 200
            wb = openpyxl.load_workbook(io.BytesIO(xlsx_rep.content))
            assert "Comparison_Matrix" in wb.sheetnames
            assert "Shopfloor_Lines" in wb.sheetnames

        # 5. 数据工坊衔接（主数据预览 & ETL 体检 & 聚类保真度 & 校准上传）
        tbl_resp = client.get(f"/api/projects/{pid}/scenarios/{base_sid}/tables/sites?limit=10")
        assert tbl_resp.status_code == 200
        assert tbl_resp.json()["total_rows"] == 30

        etl_resp = client.post("/api/studio/etl-check", json={"project_id": pid, "scenario_id": base_sid})
        assert etl_resp.status_code == 200
        assert etl_resp.json()["passed"] is True

        cl_resp = client.post(
            "/api/studio/cluster-preview",
            json={"project_id": pid, "scenario_id": base_sid, "target_skus": 4, "target_customers": 4},
        )
        assert cl_resp.status_code == 200
        assert cl_resp.json()["fidelity"]["total_demand_qty_error_pct"] < 0.01

        cal_csv = "period_id,actual_shipped_qty,actual_otif\nW01,100,0.95\nW02,100,0.95\n"
        cal_job_resp = client.post(
            "/api/studio/calibrate-upload",
            data={
                "project_id": pid,
                "scenario_id": base_sid,
                "max_rounds": "1",
                "max_evals": "4",
                "apply_yaml": "false",
            },
            files={"period_actuals": ("period_actuals.csv", cal_csv.encode("utf-8"), "text/csv")},
        )
        assert cal_job_resp.status_code == 200
        cal_jid = cal_job_resp.json()["job_id"]
        cal_deadline = time.time() + 45.0
        cal_state = None
        while time.time() < cal_deadline:
            cjs = client.get(f"/api/jobs/{cal_jid}").json()
            if cjs["status"] in ("COMPLETED", "FAILED"):
                cal_state = cjs
                break
            time.sleep(0.25)
        assert cal_state is not None and cal_state["status"] == "COMPLETED", cal_state
        assert "best_multipliers" in cal_state["result"]

        # 6. 导出 ALX Excel 并测试回传解析接口
        alx_dl = client.get(f"/api/projects/{pid}/scenarios/{base_sid}/export-alx?fmt=xlsx")
        assert alx_dl.status_code == 200
        assert len(alx_dl.content) > 10000

        if (RUNS_DIR / "base").is_dir():
            upload_files = [
                ("files", (p.name, p.read_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
                for p in sorted((RUNS_DIR / "base").glob("*.xlsx"))[:4]
            ]
            # 包含 Profit and loss 与 Production orders
            pnl_p = RUNS_DIR / "base" / "Profit and loss （所有数据）.xlsx"
            if pnl_p.is_file():
                upload_files.append(
                    ("files", (pnl_p.name, pnl_p.read_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
                )
            up_resp = client.post(
                f"/api/projects/{pid}/scenarios/{base_sid}/import-alx-results",
                files=upload_files,
            )
            assert up_resp.status_code == 200
            assert "pnl" in up_resp.json()["capabilities"]


def test_web_api_zero_case_hardcoding() -> None:
    forbidden = (
        "PLT_SZ",
        "PLT_TJ",
        "DC_SH",
        "DC_BJ",
        "DC_WH",
        "CUST_SH",
        "LINE_SZ_1",
        "SKU_A1",
        "RM_01",
        "SUP_01",
        "sandbox_24w",
    )
    api_dir = ROOT / "web" / "api"
    hits: list[str] = []
    for py_file in api_dir.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        for tok in forbidden:
            if tok in text:
                hits.append(f"{py_file.relative_to(ROOT)} -> {tok}")

    ui_src = ROOT / "web" / "ui" / "src"
    if ui_src.is_dir():
        for ext in ("*.ts", "*.tsx", "*.css"):
            for ui_file in ui_src.rglob(ext):
                text = ui_file.read_text(encoding="utf-8")
                for tok in forbidden:
                    if tok in text:
                        hits.append(f"{ui_file.relative_to(ROOT)} -> {tok}")
    assert not hits, f"web 存在案例硬编码违例: {hits}"
