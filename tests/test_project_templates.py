"""步骤 2 验证：4 套行业起手模板建库、在线编辑空工程、纯分销 DES/GFA、制造 S&OP 与安全删除测试。"""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from engine.des.contracts import DesConfig
from engine.des.runner import run_des_experiment
from engine.routing.gfa import GfaConfig, run_greenfield_analysis
from engine.sop import SopRunConfig, solve_sop_plan
from engine.storage.repository import load_bundle_from_db
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_EXAMPLE_DIR = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def test_project_templates_create_run_and_safe_cleanup(tmp_path: Path) -> None:
    """校验 4 套工程模板可通过 API 创建、独立运行各层计算并安全清理。"""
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
        # 1. 模板目录接口返回 4 套标准模板
        tpl_resp = client.get("/api/projects/templates")
        assert tpl_resp.status_code == 200
        tpl_ids = [t["template_id"] for t in tpl_resp.json()["templates"]]
        assert tpl_ids == [
            "blank",
            "distribution_only",
            "single_factory_multi_dc",
            "multi_factory_bom",
        ]

        # 2. 非法 / 保留工程 ID 隔离
        bad_id = client.post(
            "/api/projects",
            json={"project_id": "examples", "template_id": "blank"},
        )
        assert bad_id.status_code == 400
        bad_chars = client.post(
            "/api/projects",
            json={"project_id": "../escape", "template_id": "blank"},
        )
        assert bad_chars.status_code == 400

        # 3. 空白工程建库 + 预览空表 + 在线写入站点行
        r_blank = client.post(
            "/api/projects",
            json={
                "project_id": "proj_blank",
                "template_id": "blank",
                "description": "空白自建测试",
                "horizon_weeks": 8,
            },
        )
        assert r_blank.status_code == 200
        assert r_blank.json()["project_id"] == "proj_blank"

        # 重复 ID 冲突校验
        r_dup = client.post(
            "/api/projects",
            json={"project_id": "proj_blank", "template_id": "blank"},
        )
        assert r_dup.status_code == 409

        blank_scen = r_blank.json()["scenarios"][0]
        sites_prev = client.get(f"/api/projects/proj_blank/scenarios/{blank_scen}/tables/sites")
        assert sites_prev.status_code == 200
        assert sites_prev.json()["total_rows"] == 0

        put_site = client.put(
            f"/api/projects/proj_blank/scenarios/{blank_scen}/tables/sites",
            json={
                "rows": [
                    {
                        "site_id": "DC_ONLY_1",
                        "site_name": "测试华东仓",
                        "site_type": "DC",
                        "latitude": 31.23,
                        "longitude": 121.47,
                        "timezone": "Asia/Shanghai",
                        "open_hours_json": '{"shipping":"08:00-20:00"}',
                        "dock_gates_count": 2,
                        "city": "上海",
                        "region": "华东",
                        "country": "China",
                    }
                ],
                "dry_run": False,
                "write_back_csv": True,
            },
        )
        assert put_site.status_code == 200
        assert put_site.json()["saved"] is True

        # 4. 纯分销物流网络（0工厂/0BOM）：DES 守恒+采购成本为正 + GFA 可解
        r_dist = client.post(
            "/api/projects",
            json={"project_id": "proj_dist", "template_id": "distribution_only"},
        )
        assert r_dist.status_code == 200
        b_dist = load_bundle_from_db(cfg.project_db, "proj_dist", r_dist.json()["scenarios"][0])
        assert (b_dist.sites["site_type"] == "FACTORY").sum() == 0
        des_dist = run_des_experiment(b_dist, config=DesConfig(n_replications=2, parallel_mode="serial"))
        assert des_dist.conservation_audit.passed
        assert des_dist.pnl_balanced
        assert des_dist.pnl["Inventory Spend"] > 0.0
        assert des_dist.pnl["Revenue"] > 0.0
        assert des_dist.service_level_summary["orders_end_mean"] > 0.9
        gfa_dist = run_greenfield_analysis(
            b_dist, config=GfaConfig(new_facilities_count=2, routing_mode="haversine")
        )
        assert gfa_dist.solver_status == "OPTIMAL"

        # 5. 单厂多仓 & 多厂 BOM 模板：DES 与 S&OP 均一次可解
        for pid, tpl in (("proj_1fac", "single_factory_multi_dc"), ("proj_mfac", "multi_factory_bom")):
            resp = client.post("/api/projects", json={"project_id": pid, "template_id": tpl})
            assert resp.status_code == 200
            sc_id = resp.json()["scenarios"][0]
            bundle = load_bundle_from_db(cfg.project_db, pid, sc_id)
            des_res = run_des_experiment(bundle, config=DesConfig(n_replications=2, parallel_mode="serial"))
            assert des_res.conservation_audit.passed
            assert des_res.pnl_balanced
            sop_res = solve_sop_plan(bundle, config=SopRunConfig(horizon_months=6, strategy="mip_optimal"))
            assert sop_res.solver_status in ("OPTIMAL", "FEASIBLE")
            assert sop_res.summary["fill_rate"] >= 0.99

        # 6. 安全清理验证：delete_files=true 清理新建工程目录，但不删除 examples 源文件
        assert (cases_dir / "proj_dist" / "case.yaml").is_file()
        del_dist = client.delete("/api/projects/proj_dist", params={"delete_files": "true"})
        assert del_dist.status_code == 200
        assert del_dist.json()["files_deleted"] is True
        assert not (cases_dir / "proj_dist").exists()

        assert client.post("/api/projects/examples/sandbox_24w/load", json={"include_demo_runs": False}).status_code == 200
        del_ex = client.delete("/api/projects/sandbox_24w", params={"delete_files": "true"})
        assert del_ex.status_code == 200
        assert del_ex.json()["files_deleted"] is False
        assert (examples_dir / "sandbox_24w" / "case.yaml").is_file()
