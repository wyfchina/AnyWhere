"""步骤 3 验证：标准多 Sheet 主数据 Excel 模板下载、dry-run 逐表校验、建库跑通 DES 及导出再导入测试。"""

from __future__ import annotations

import io
from pathlib import Path

import openpyxl
from fastapi.testclient import TestClient

from engine.des.contracts import DesConfig
from engine.des.runner import run_des_experiment
from engine.storage.repository import load_bundle_from_db
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_excel_template_validate_commit_and_roundtrip(tmp_path: Path) -> None:
    """验证下载模板、预校验拦截错误、正常建库运行 DES 以及导出再导入闭环。"""
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    examples_dir = cases_dir / "examples"
    examples_dir.mkdir(parents=True, exist_ok=True)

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
        # 1. 下载多表 Excel 标准模板（纯分销网络）
        tpl_resp = client.get(
            "/api/projects/excel-template",
            params={"template_id": "distribution_only", "include_sample_rows": "true"},
        )
        assert tpl_resp.status_code == 200
        assert "spreadsheetml" in tpl_resp.headers["content-type"]
        tpl_bytes = tpl_resp.content

        wb = openpyxl.load_workbook(io.BytesIO(tpl_bytes), data_only=True)
        assert "填报说明" in wb.sheetnames
        assert "project_meta" in wb.sheetnames
        assert {"sites", "products", "transport_lanes", "distribution_edges", "demand_orders"}.issubset(
            wb.sheetnames
        )
        assert wb["sites"]["C1"].comment is not None
        wb.close()

        # 2. 破坏数据验证 dry-run 精确报错 & dry_run=false 返回 422 阻止建库
        wb_bad = openpyxl.load_workbook(io.BytesIO(tpl_bytes))
        wb_bad["sites"]["C2"].value = "UNKNOWN_TYPE"  # 非法 site_type
        wb_bad["inventory_policies"]["E2"].value = 50.0  # target_max_S(50) < safety_stock_s(160)
        bad_buf = io.BytesIO()
        wb_bad.save(bad_buf)
        wb_bad.close()

        bad_dry = client.post(
            "/api/projects/import-excel",
            files={"file": ("bad.xlsx", bad_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"project_id": "bad_proj_1", "dry_run": "true"},
        )
        assert bad_dry.status_code == 200
        bd_json = bad_dry.json()
        assert bd_json["valid"] is False
        assert bd_json["saved"] is False
        assert bd_json["total_errors"] >= 2
        # P3.1 契约：行级错误由规范字段模型在 sheet 级报告（带稳定错误码与单元格定位）；
        # 存在行级 ERROR 时不再执行跨表体检，避免对不完整数据框误报外键/图边问题。
        sheet_errors = [e for rep in bd_json["sheet_reports"] for e in rep["errors"]]
        sheet_issues = [iss for rep in bd_json["sheet_reports"] for iss in rep["issues"]]
        assert any("site_type" in e or "target_max_S" in e for e in sheet_errors)
        for code, field in (("E_ENUM", "site_type"), ("E_CROSS_FIELD", "target_max_S")):
            matched = [iss for iss in sheet_issues if iss["code"] == code and iss["field"] == field]
            assert matched, f"缺少 {code}（{field}）结构化问题"
            assert all(iss["severity"] == "ERROR" for iss in matched)
            assert all(iss["row_index"] is not None for iss in matched)
        assert bd_json["cross_table_errors"] == []
        assert bd_json["cross_table_warnings"] == []
        assert bd_json["cross_table_issues"] == []

        bad_commit = client.post(
            "/api/projects/import-excel",
            files={"file": ("bad.xlsx", bad_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"project_id": "bad_proj_1", "dry_run": "false"},
        )
        assert bad_commit.status_code == 422
        assert not (cases_dir / "bad_proj_1").exists()

        # 3. 正常模板 dry_run=true -> dry_run=false 一键建库入库并跑通 DES
        ok_dry = client.post(
            "/api/projects/import-excel",
            files={"file": ("ok.xlsx", tpl_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"project_id": "excel_dist_ok", "description": "Excel 导入分销工程", "dry_run": "true"},
        )
        assert ok_dry.status_code == 200
        oj = ok_dry.json()
        assert oj["valid"] is True
        assert oj["saved"] is False
        assert oj["summary"]["sites_count"] == 7
        assert oj["summary"]["orders_count"] == 96

        ok_commit = client.post(
            "/api/projects/import-excel",
            files={"file": ("ok.xlsx", tpl_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"project_id": "excel_dist_ok", "description": "Excel 导入分销工程", "dry_run": "false"},
        )
        assert ok_commit.status_code == 200
        cj = ok_commit.json()
        assert cj["saved"] is True
        assert cj["project_id"] == "excel_dist_ok"
        assert (cases_dir / "excel_dist_ok" / "case.yaml").is_file()

        bundle = load_bundle_from_db(cfg.project_db, "excel_dist_ok", cj["scenarios"][0])
        des_res = run_des_experiment(bundle, config=DesConfig(n_replications=2, parallel_mode="serial"))
        assert des_res.conservation_audit.passed
        assert des_res.pnl_balanced
        assert des_res.pnl["Profit"] > 0.0

        # 4. 重名拦截 & 场景导出为可编辑主数据 Excel 后改名再导入（往返闭环）
        dup_dry = client.post(
            "/api/projects/import-excel",
            files={"file": ("ok.xlsx", tpl_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"project_id": "excel_dist_ok", "dry_run": "true"},
        )
        assert dup_dry.status_code == 200
        assert dup_dry.json()["valid"] is False

        exp_resp = client.get(
            f"/api/projects/excel_dist_ok/scenarios/{cj['scenarios'][0]}/export-master-excel"
        )
        assert exp_resp.status_code == 200
        rt_commit = client.post(
            "/api/projects/import-excel",
            files={"file": ("reimport.xlsx", exp_resp.content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"project_id": "excel_dist_clone", "dry_run": "false"},
        )
        assert rt_commit.status_code == 200
        assert rt_commit.json()["saved"] is True
        assert len(client.get("/api/projects").json()["projects"]) == 2
