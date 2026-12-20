"""步骤 1 验证：空工作区干净启动、内置示例库按需载入与安全卸载闭环测试。"""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_EXAMPLE_DIR = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def test_empty_workspace_clean_boot_and_example_lifecycle(tmp_path: Path) -> None:
    """验证空 cases/ 启动时不自动灌入 24W，支持按需载入示例及移出工程（保留源文件）。"""
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    examples_dir = cases_dir / "examples"
    examples_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SANDBOX_EXAMPLE_DIR, examples_dir / "sandbox_24w")

    # 在 examples 外再放一个仅存在于二级 benchmarks/ 的目录，校验同样不会被误当工程导入
    benchmarks_dir = cases_dir / "benchmarks"
    benchmarks_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SANDBOX_EXAMPLE_DIR, benchmarks_dir / "bm_dummy")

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
        # 1. 空工作区启动：GET /api/projects 为空
        p0 = client.get("/api/projects")
        assert p0.status_code == 200
        assert p0.json()["projects"] == []

        # 2. 示例库发现：能列出 sandbox_24w 且 already_loaded=False
        ex_list = client.get("/api/projects/examples")
        assert ex_list.status_code == 200
        examples = ex_list.json()["examples"]
        assert len(examples) == 1
        assert examples[0]["example_id"] == "sandbox_24w"
        assert examples[0]["project_id"] == "sandbox_24w"
        assert examples[0]["already_loaded"] is False
        assert examples[0]["site_count"] > 0
        assert examples[0]["sku_count"] > 0

        # 3. 非法 / 不存在的示例 ID 报错隔离
        assert client.post("/api/projects/examples/not_found/load", json={}).status_code == 404
        assert client.post("/api/projects/examples/bad.id/load", json={}).status_code == 400

        # 4. 按需载入 sandbox_24w（不载入参考运行，仅载入工程与场景）
        load_resp = client.post(
            "/api/projects/examples/sandbox_24w/load",
            json={"include_demo_runs": False},
        )
        assert load_resp.status_code == 200
        loaded = load_resp.json()
        assert loaded["project_id"] == "sandbox_24w"
        assert len(loaded["scenarios"]) >= 3

        p1 = client.get("/api/projects").json()["projects"]
        assert len(p1) == 1
        assert p1[0]["project_id"] == "sandbox_24w"
        assert client.get("/api/projects/examples").json()["examples"][0]["already_loaded"] is True

        # 5. 从工作区移出工程：数据库清空且源文件完好保留
        del_resp = client.delete("/api/projects/sandbox_24w")
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted_scenarios"] >= 3
        assert client.get("/api/projects").json()["projects"] == []
        assert client.get("/api/projects/examples").json()["examples"][0]["already_loaded"] is False
        assert (examples_dir / "sandbox_24w" / "case.yaml").is_file()
        assert client.delete("/api/projects/sandbox_24w").status_code == 404
