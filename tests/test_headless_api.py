"""Phase 3 / 3.2：``/api/v1/headless/*`` 真实接口端到端验收（6 组）+ 4.1-2 假设台账（1 组）
+ 4.2-1 GFA 一键入口（1 组）+ 4.2-2 NO→DES 桥接与 job→缺口闭环（3 组）。

覆盖 3.2 验收门槛：

1. **鉴权矩阵**：未配置 ``ANYLO_API_TOKENS`` 时回环放行、非回环 ``403``；
   配置后缺头 / 错头 ``401``、正确 Bearer 放行；
2. **无状态** ``/validate`` 与 ``/no/solve``：JSON 与 ZIP 均跑通并产出全路径 4 视图 +
   ``run_manifest``；含 ERROR 输入被 ``422`` 硬阻断（带 ``skip_gate=true`` 仍阻断）；
   不可行案例返回结构化中文 IIS；
3. **幂等**：相同 ``Idempotency-Key`` 重复 ``POST /no/solve`` 与 ``POST /batches``
   返回原 ID、不重复求解；
4. **批跑与取消**：8 组情景矩阵并发跑通 + 帕累托对比表；运行中
   ``POST /jobs/{id}/cancel`` 与 ``POST /batches/{id}/cancel`` 真实终止子进程树；
5. **Webhook**：本地临时 HTTP 接收器验证成功投递、3 次重试、目标不可达不影响任务 ``SUCCEEDED``；
6. **既有** ``/api/*`` **零破坏**：路由清单与前缀隔离、``/api/health`` 正常。

夹具说明：

* 真实案例 ``cases/benchmarks/bm_t1_single_chain`` 的 ``base/`` 缺 ``production_shift_tiers.csv``，
  因此在**临时副本**中补一份 DEFAULT 阶梯行；``cases/`` 只读目录本身不被改动；
* ``/batches`` 需要通过 P3.3 运行硬门禁的工程情景：夹具用**临时 project DB** +
  临时 ``cases_dir``（``sync_workspace_to_db`` 导入）后调用 ``confirm_scenario_inputs``
  确认输入版本；**绝不指向** ``output/project.sqlite``（lifespan 会写库）；
* 取消用例的长耗时任务通过协调器直接登记（3.1 诊断性 ``hold_seconds`` 钩子），
  被测对象是 HTTP 取消端点本身——必须真实终止子进程树。
"""

from __future__ import annotations

import copy
import csv
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from engine.headless.inputs import CASE_TABLE_CSV_FILES
from engine.run_gate import confirm_scenario_inputs
from web.api.bootstrap import sync_workspace_to_db
from web.api.config import AppConfig
from web.api.main import create_app

ROOT = Path(__file__).resolve().parents[1]
CASE_SOURCE = ROOT / "cases" / "benchmarks" / "bm_t1_single_chain"
HEADLESS_PREFIX = "/api/v1/headless"
TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"}

TIER_COLUMNS = (
    "line_id",
    "base_shifts",
    "max_shifts",
    "hours_per_shift_month",
    "calibrated_effective_cap_ratio",
    "extra_shift_fixed_cost_cny_per_month",
    "max_overtime_hours_per_month",
    "overtime_cost_cny_per_hour",
    "subcontract_allowed",
    "subcontract_max_units_per_month",
    "subcontract_premium_cny_per_unit",
)

HOLD_CHILD_PATTERN = re.compile(r"hold_child_pid=(\d+)")


# ---------------------------------------------------------------- 夹具与工具


@pytest.fixture(scope="module")
def case_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """真实案例的临时副本 + 班次阶梯夹具（不改动 ``cases/``）。"""
    target = tmp_path_factory.mktemp("headless_api_case") / "bm_t1_single_chain"
    shutil.copytree(CASE_SOURCE, target)
    lines_csv = target / "base" / "production_lines.csv"
    line_ids = [
        row.split(",")[0].strip()
        for row in lines_csv.read_text(encoding="utf-8").splitlines()[1:]
        if row.strip()
    ]
    rows = [",".join(TIER_COLUMNS)]
    for line_id in line_ids:
        rows.append(
            ",".join(
                [
                    line_id,
                    "1",
                    "3",
                    "160.0",
                    "1.0",
                    "1000.0",
                    "40.0",
                    "50.0",
                    "True",
                    "0.0",
                    "0.0",
                ]
            )
        )
    (target / "base" / "production_shift_tiers.csv").write_text(
        "\n".join(rows) + "\n", encoding="utf-8"
    )
    return target


@pytest.fixture(scope="module")
def json_tables(case_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """案例目录 → JSON 表字典（表名 → 记录列表），供无状态接口使用。"""
    inverse = {filename: name for name, filename in CASE_TABLE_CSV_FILES.items()}
    tables: dict[str, list[dict[str, Any]]] = {}
    for csv_path in sorted((case_dir / "base").glob("*.csv")):
        name = inverse.get(csv_path.name)
        if not name:
            continue
        frame = pd.read_csv(csv_path, keep_default_na=True)
        tables[name] = json.loads(frame.to_json(orient="records"))
    return tables


@pytest.fixture(scope="module")
def zip_package(case_dir: Path) -> bytes:
    """案例目录 → ZIP 案例包字节。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(case_dir.rglob("*")):
            if path.is_file():
                archive.write(path, arcname=path.relative_to(case_dir).as_posix())
    return buffer.getvalue()


@dataclass
class _Api:
    """已启动 lifespan 的测试应用上下文。"""

    client: TestClient
    app: Any
    cfg: AppConfig
    project_id: str
    scenario_id: str
    coordinator: Any
    notifier: Any


@pytest.fixture()
def api(tmp_path: Path, case_dir: Path) -> Any:
    """临时工程库 + 临时案例目录 + 已确认输入版本的 headless 应用。"""
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    shutil.copytree(case_dir, cases_dir / case_dir.name)

    cfg = AppConfig(
        root_dir=ROOT,
        project_db=tmp_path / "project.sqlite",
        cases_dir=cases_dir,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "ui_dist",
        auto_bootstrap=True,
        routing_cache_db=tmp_path / "routing_cache.sqlite",
        headless_state_db=tmp_path / "headless_state.sqlite",
        headless_max_concurrency=2,
        headless_enabled=True,
    )
    app = create_app(cfg)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        synced = sync_workspace_to_db(cfg)
        assert synced["synced_projects"], "临时案例未导入工程库"
        project = synced["synced_projects"][0]
        project_id = str(project["project_id"])
        scenario_id = str(project["scenarios"][0])
        decision = confirm_scenario_inputs(cfg.project_db, project_id, scenario_id)
        assert decision.passed, f"夹具输入版本确认失败：{decision.to_dict()}"
        yield _Api(
            client=client,
            app=app,
            cfg=cfg,
            project_id=project_id,
            scenario_id=scenario_id,
            coordinator=app.state.headless_coordinator,
            notifier=app.state.headless_notifier,
        )


def _solve_payload(tables: dict[str, list[dict[str, Any]]], **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "case_id": "headless_api_case",
        "tables": tables,
        "level": "L0",
        "config": {"period_days": 30, "num_periods": 6, "time_limit_seconds": 60.0},
        "include_paths": True,
        "sync": True,
    }
    payload.update(overrides)
    return payload


def _pid_alive(pid: int) -> bool:
    """进程是否仍存活（Windows 走 ``tasklist``，POSIX 走 ``/proc``）。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        completed = subprocess.run(  # noqa: S603
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        rows = [row for row in csv.reader((completed.stdout or "").splitlines()) if row]
        return any(len(row) > 1 and row[1].strip() == str(pid) for row in rows)
    return Path(f"/proc/{pid}").exists()


def _wait_until(predicate: Callable[[], bool], *, timeout: float = 60.0, interval: float = 0.2) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"等待条件超时（{timeout}s）")


def _wait_pid_gone(pid: int, *, timeout: float = 30.0) -> None:
    _wait_until(lambda: not _pid_alive(pid), timeout=timeout)


def _hold_request(case_dir: Path, *, hold_seconds: float = 120.0, hold_child: bool = True) -> dict[str, Any]:
    """诊断性长耗时任务（3.1 钩子），仅用于取消端点验收。"""
    return {
        "job_type": "NO_SOLVE",
        "level": "L0",
        "input": {"case_dir": str(case_dir), "scenario": "baseline"},
        "config": {"period_days": 30, "num_periods": 6, "time_limit_seconds": 30.0},
        "hold_seconds": hold_seconds,
        "hold_child": hold_child,
    }


def _wait_job_terminal(client: TestClient, job_id: str, *, timeout: float = 600.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"{HEADLESS_PREFIX}/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()["job"]
        if str(last["status"]) in TERMINAL_STATUSES:
            return last
        time.sleep(0.5)
    raise AssertionError(f"任务未在 {timeout}s 内进入终态：{last}")


class _WebhookReceiver:
    """本地临时 HTTP 接收器（前 ``fail_first`` 次返回 500，之后 200）。"""

    def __init__(self, *, fail_first: int = 0) -> None:
        self.requests: list[dict[str, Any]] = []
        self._fail_first = int(fail_first)
        self._lock = threading.Lock()
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
                length = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(length) if length else b""
                try:
                    payload = json.loads(body.decode("utf-8") or "{}")
                except json.JSONDecodeError:
                    payload = {"_raw": body.decode("utf-8", "replace")}
                with outer._lock:
                    outer.requests.append(payload if isinstance(payload, dict) else {"_raw": payload})
                    attempt = len(outer.requests)
                status = 500 if attempt <= outer._fail_first else 200
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args: Any) -> None:  # noqa: D102 - 静默测试接收器
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/hook"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


# ---------------------------------------------------------------- 1 鉴权矩阵


def test_auth_matrix_loopback_token_and_remote(api: _Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """未配置 token：回环放行、非回环 403；配置后：无头 / 错头 401、正确 Bearer 放行。"""
    monkeypatch.delenv("ANYLO_API_TOKENS", raising=False)

    allowed = api.client.get(f"{HEADLESS_PREFIX}/jobs")
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["count"] == 0

    remote = TestClient(api.app, client=("10.1.2.3", 50000))
    forbidden = remote.get(f"{HEADLESS_PREFIX}/jobs")
    assert forbidden.status_code == 403, forbidden.text
    assert forbidden.json()["detail"]["error"] == "FORBIDDEN"

    monkeypatch.setenv("ANYLO_API_TOKENS", "s3cret-token,another-token")
    missing = api.client.get(f"{HEADLESS_PREFIX}/jobs")
    assert missing.status_code == 401, missing.text
    assert missing.headers.get("WWW-Authenticate") == "Bearer"

    wrong = api.client.get(
        f"{HEADLESS_PREFIX}/jobs", headers={"Authorization": "Bearer nope"}
    )
    assert wrong.status_code == 401, wrong.text

    good = api.client.get(
        f"{HEADLESS_PREFIX}/jobs", headers={"Authorization": "Bearer s3cret-token"}
    )
    assert good.status_code == 200, good.text

    # 配置 token 后回环不再豁免
    assert remote.get(f"{HEADLESS_PREFIX}/jobs").status_code == 401


# ---------------------------------------------------------------- 2 无状态校验与求解


def test_validate_json_ok_and_error_input_blocked(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """``/validate``：合法输入 200；含 ERROR 输入 422（带 ``skip_gate`` 仍阻断）。"""
    ok = api.client.post(
        f"{HEADLESS_PREFIX}/validate",
        json={"case_id": "headless_api_case", "tables": json_tables},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["ok"] is True
    assert body["report"]["counts"].get("ERROR", 0) == 0

    broken = copy.deepcopy(json_tables)
    broken["demand_orders"][0]["order_qty"] = -5.0
    blocked = api.client.post(
        f"{HEADLESS_PREFIX}/validate",
        json={"case_id": "headless_api_case", "tables": broken, "skip_gate": True},
    )
    assert blocked.status_code == 422, blocked.text
    detail = blocked.json()["detail"]
    assert detail["error"] == "VALIDATION_ERROR"
    assert detail["report"]["counts"]["ERROR"] >= 1
    assert any(issue["table"] == "demand_orders" for issue in detail["report"]["issues"])
    assert detail["report"]["error_messages"]


def test_solve_json_sync_returns_paths_and_manifest(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """JSON 同步求解：全路径 4 视图 + ``run_manifest`` 摘要 + 目标分解 + 服务水平。"""
    response = api.client.post(f"{HEADLESS_PREFIX}/no/solve", json=_solve_payload(json_tables))
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["job"]["status"] == "SUCCEEDED"
    assert body["result"]["solve_status"] in {"OPTIMAL", "FEASIBLE"}
    assert body["result"]["summary"]["cost_breakdown"]
    assert body["result"]["summary"]["service"]["service_level"] >= 0.0

    paths = body["result"]["summary"]["paths"]
    assert set(paths) == {
        "path_detail",
        "gross_margin",
        "product_profitability",
        "destination_profitability",
    }
    assert "tables/paths/path_detail.csv" in body["tables"]
    assert "tables/paths/gross_margin.csv" in body["tables"]

    manifest = body["manifest_summary"]
    assert manifest["status"] == "SUCCEEDED"
    assert manifest["input_sha256"] and manifest["output_sha256"]
    assert manifest["kpi_publishable"] is not None

    # 生命周期查询与产物端点
    job_id = body["job"]["job_id"]
    assert api.client.get(f"{HEADLESS_PREFIX}/jobs/{job_id}").status_code == 200
    manifest_raw = api.client.get(f"{HEADLESS_PREFIX}/jobs/{job_id}/manifest")
    assert manifest_raw.status_code == 200
    assert json.loads(manifest_raw.text)["job_id"] == job_id
    result = api.client.get(f"{HEADLESS_PREFIX}/jobs/{job_id}/result?include_tables=true")
    assert result.status_code == 200
    assert "tables/paths/path_detail.csv" in result.json()["tables"]
    assert api.client.get(f"{HEADLESS_PREFIX}/jobs/{job_id}/manifest").status_code == 200
    assert api.client.get(f"{HEADLESS_PREFIX}/jobs/does-not-exist").status_code == 404


def test_solve_zip_package_sync(api: _Api, zip_package: bytes) -> None:
    """ZIP 案例包同步求解：跑通并产出全路径 4 视图 + ``run_manifest``。"""
    response = api.client.post(
        f"{HEADLESS_PREFIX}/no/solve",
        params={
            "level": "L0",
            "sync": "true",
            "include_paths": "true",
            "config": json.dumps(
                {"period_days": 30, "num_periods": 6, "time_limit_seconds": 60.0}
            ),
        },
        content=zip_package,
        headers={"Content-Type": "application/zip"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["job"]["status"] == "SUCCEEDED"
    assert body["manifest_summary"]["input_sha256"]
    assert set(body["result"]["summary"]["paths"]) == {
        "path_detail",
        "gross_margin",
        "product_profitability",
        "destination_profitability",
    }


def test_solve_blocks_error_input_even_with_skip_gate(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """零 ERROR 硬门禁：含 ERROR 输入一律 422，且**不创建任何任务**。"""
    broken = copy.deepcopy(json_tables)
    broken["demand_orders"][0]["order_qty"] = -5.0
    payload = _solve_payload(broken, skip_gate=True, force=True, allow_errors=True)
    response = api.client.post(f"{HEADLESS_PREFIX}/no/solve", json=payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["error"] == "VALIDATION_ERROR"
    assert api.client.get(f"{HEADLESS_PREFIX}/jobs").json()["count"] == 0


def test_infeasible_case_returns_structured_chinese_iis(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """不可行案例：任务 ``SUCCEEDED``、求解状态 ``INFEASIBLE``、返回结构化中文 IIS。"""
    scaled = copy.deepcopy(json_tables)
    for row in scaled["demand_orders"]:
        row["order_qty"] = float(row["order_qty"]) * 1000.0
    payload = _solve_payload(
        scaled,
        level="L1",
        config={
            "period_days": 30,
            "num_periods": 6,
            "time_limit_seconds": 60.0,
            "allow_unmet_demand": False,
        },
        include_paths=False,
    )
    response = api.client.post(f"{HEADLESS_PREFIX}/no/solve", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["job"]["status"] == "SUCCEEDED"
    assert body["result"]["solve_status"] == "INFEASIBLE"

    iis = body["result"]["summary"]["iis"]
    assert iis is not None, "不可行结果必须给出结构化 IIS"
    assert {"extracted", "error", "method", "constraints", "var_bounds"} <= set(iis)
    if iis.get("extracted"):
        assert iis["constraints"] or iis["var_bounds"]
        for item in iis["constraints"]:
            assert {"name", "side", "description_zh", "suggested_action_zh"} <= set(item)
        for item in iis["var_bounds"]:
            assert {"name", "bound", "value", "description_zh"} <= set(item)
        assert any(
            item.get("description_zh") for item in list(iis["constraints"]) + list(iis["var_bounds"])
        ), "结构化 IIS 至少要给出一条中文说明"


# ---------------------------------------------------------------- 3 幂等


def test_solve_idempotency_key_returns_same_job(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """相同 ``Idempotency-Key`` 重复提交 → 同一 ``job_id``、不重复求解。"""
    payload = _solve_payload(json_tables, sync=False, include_paths=False)
    headers = {"Idempotency-Key": "idem-solve-1"}

    first = api.client.post(f"{HEADLESS_PREFIX}/no/solve", json=payload, headers=headers)
    assert first.status_code == 202, first.text
    second = api.client.post(f"{HEADLESS_PREFIX}/no/solve", json=payload, headers=headers)
    assert second.status_code == 202, second.text

    assert first.json()["created"] is True
    assert second.json()["created"] is False
    assert second.json()["job_id"] == first.json()["job_id"]

    job_id = first.json()["job_id"]
    final = _wait_job_terminal(api.client, job_id)
    assert final["status"] == "SUCCEEDED"
    assert api.client.get(f"{HEADLESS_PREFIX}/jobs").json()["count"] == 1


def test_batch_idempotency_key_returns_same_batch(api: _Api) -> None:
    """相同 ``Idempotency-Key`` 重复 ``POST /batches`` → 同一 ``batch_id``、不重复展开。"""
    body = {
        "project_id": api.project_id,
        "scenario_id": api.scenario_id,
        "level": "L0",
        "config": {"period_days": 30, "num_periods": 6, "time_limit_seconds": 60.0},
        "matrix": {"demand_multiplier": [1.0, 1.1]},
    }
    headers = {"Idempotency-Key": "idem-batch-1"}

    first = api.client.post(f"{HEADLESS_PREFIX}/batches", json=body, headers=headers)
    assert first.status_code == 202, first.text
    second = api.client.post(f"{HEADLESS_PREFIX}/batches", json=body, headers=headers)
    assert second.status_code == 202, second.text

    assert first.json()["created"] is True
    assert second.json()["created"] is False
    assert second.json()["batch_id"] == first.json()["batch_id"]
    assert len(first.json()["jobs"]) == 2

    cancel = api.client.post(f"{HEADLESS_PREFIX}/batches/{first.json()['batch_id']}/cancel")
    assert cancel.status_code == 200, cancel.text


# ---------------------------------------------------------------- 4 批跑与取消


def test_batch_matrix_runs_concurrently_with_pareto_table(api: _Api) -> None:
    """8 组情景矩阵并发跑通，返回子项进度、横向对比汇总表与帕累托非支配推荐标记。"""
    body = {
        "project_id": api.project_id,
        "scenario_id": api.scenario_id,
        "level": "L0",
        "config": {"period_days": 30, "num_periods": 6, "time_limit_seconds": 60.0},
        "matrix": {"demand_multiplier": [0.7, 0.85, 1.0, 1.15]},
        "variants": [
            {
                "variant_id": "v5_no_unmet",
                "label": "不允许缺货",
                "demand_multiplier": 1.0,
                "config": {"allow_unmet_demand": False},
            },
            {
                "variant_id": "v6_dc_consider",
                "label": "DC 列为候选",
                "candidate_site_states": {"DC_01": "CONSIDER"},
            },
            {
                "variant_id": "v7_first_period_up",
                "label": "首期需求 +20%",
                "period_demand_multipliers": {"0": 1.2},
            },
            {
                "variant_id": "v8_dc_exclude",
                "label": "DC 排除",
                "candidate_site_states": {"DC_01": "EXCLUDE"},
            },
        ],
    }
    created = api.client.post(f"{HEADLESS_PREFIX}/batches", json=body)
    assert created.status_code == 202, created.text
    payload = created.json()
    batch_id = payload["batch_id"]
    assert payload["total_items"] == 8
    assert len(payload["jobs"]) == 8

    deadline = time.monotonic() + 900.0
    detail: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = api.client.get(f"{HEADLESS_PREFIX}/batches/{batch_id}")
        assert response.status_code == 200, response.text
        detail = response.json()
        by_status = detail["progress"]["by_status"]
        if not (set(by_status) - TERMINAL_STATUSES):
            break
        time.sleep(1.0)
    else:  # pragma: no cover - 超时即失败
        raise AssertionError(f"批跑未在 900s 内全部终态：{detail.get('progress')}")

    assert detail["progress"]["total"] == 8
    assert detail["progress"]["succeeded"] == 8, detail["items"]
    assert detail["batch"]["status"] == "SUCCEEDED"

    comparison = detail["comparison"]
    assert len(comparison) == 8
    assert all(row["objective_total"] is not None for row in comparison)
    assert all(row["input_sha256"] and row["output_sha256"] for row in comparison)
    assert all(row["service_level"] is not None for row in comparison)
    assert any(row["variant"] for row in comparison)

    pareto = detail["pareto"]
    assert pareto["axes"] == {"minimize": ["objective_total"], "maximize": ["service_level"]}
    assert pareto["front"], "帕累托前沿不应为空"
    assert pareto["recommended_job_id"] in pareto["front"]
    assert sum(1 for row in comparison if row["recommended"]) == 1
    assert {row["job_id"] for row in comparison if row["pareto_front"]} == set(pareto["front"])

    # 子项任务可单独查询，且与批次汇总一致
    listed = api.client.get(f"{HEADLESS_PREFIX}/jobs", params={"batch_id": batch_id})
    assert listed.status_code == 200
    assert listed.json()["count"] == 8

    assert api.client.get(f"{HEADLESS_PREFIX}/batches/does-not-exist").status_code == 404


def test_batch_requires_run_gate_confirmation(api: _Api, case_dir: Path) -> None:
    """P3.3 运行硬门禁零绕过：未确认输入版本的工程情景提交批跑 → ``409 NOT_CONFIRMED``。"""
    # 追加一个未确认输入版本的工程（同案例副本，仅改 case_id）
    second_dir = Path(api.cfg.cases_dir) / "bm_t1_unconfirmed"
    shutil.copytree(case_dir, second_dir)
    manifest_path = second_dir / "case.yaml"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace(
            "case_id: bm_t1_single_chain", "case_id: bm_t1_unconfirmed"
        ),
        encoding="utf-8",
    )
    synced = sync_workspace_to_db(api.cfg)
    target = next(
        item for item in synced["synced_projects"] if item["project_id"] == "bm_t1_unconfirmed"
    )

    body = {
        "project_id": str(target["project_id"]),
        "scenario_id": str(target["scenarios"][0]),
        "level": "L0",
        "matrix": {"demand_multiplier": [1.0]},
    }
    response = api.client.post(f"{HEADLESS_PREFIX}/batches", json=body)
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["reason_code"] in {"NOT_CONFIRMED", "DATA_CHANGED", "VALIDATION_ERROR"}
    assert api.client.get(f"{HEADLESS_PREFIX}/jobs").json()["count"] == 0


def test_cancel_running_job_via_api_kills_process_tree(api: _Api, case_dir: Path) -> None:
    """运行中 ``POST /jobs/{id}/cancel``：真实终止子进程树，状态 ``CANCELLED``。"""
    coordinator = api.coordinator
    job = coordinator.submit_job(_hold_request(case_dir), timeout_seconds=600.0)
    job_id = str(job["job_id"])

    def _running() -> bool:
        coordinator.poll()
        row = coordinator.get_job(job_id)
        return bool(row and row["status"] == "RUNNING" and row["pid"])

    _wait_until(_running, timeout=120)
    worker_pid = int(coordinator.get_job(job_id)["pid"])
    log_path = Path(job["artifact_dir"]) / "worker.log"
    _wait_until(
        lambda: bool(
            HOLD_CHILD_PATTERN.search(log_path.read_text(encoding="utf-8", errors="replace"))
        ),
        timeout=120,
    )
    child_pid = int(
        HOLD_CHILD_PATTERN.search(log_path.read_text(encoding="utf-8", errors="replace")).group(1)
    )
    assert _pid_alive(worker_pid)
    assert _pid_alive(child_pid)

    cancelled = api.client.post(f"{HEADLESS_PREFIX}/jobs/{job_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["cancelled"] is True
    assert body["job"]["status"] == "CANCELLED"
    assert body["job"]["error_code"] == "CANCELLED"

    _wait_pid_gone(worker_pid)
    _wait_pid_gone(child_pid)

    manifest = api.client.get(f"{HEADLESS_PREFIX}/jobs/{job_id}/manifest")
    assert manifest.status_code == 200
    assert json.loads(manifest.text)["status"] == "CANCELLED"


def test_cancel_batch_via_api_kills_running_children(api: _Api, case_dir: Path) -> None:
    """运行中 ``POST /batches/{id}/cancel``：运行中子任务被真实终止，批次汇总为 ``CANCELLED``。"""
    coordinator = api.coordinator
    batch = coordinator.submit_batch(
        [_hold_request(case_dir, hold_child=False) for _ in range(2)],
        batch_type="BATCH_SWEEP",
        timeout_seconds=600.0,
    )
    batch_id = str(batch["batch_id"])
    job_ids = [str(job["job_id"]) for job in batch["jobs"]]

    def _any_running() -> bool:
        coordinator.poll()
        return any(
            (coordinator.get_job(job_id) or {}).get("status") == "RUNNING"
            for job_id in job_ids
        )

    _wait_until(_any_running, timeout=120)
    running_pids = [
        int(coordinator.get_job(job_id)["pid"])
        for job_id in job_ids
        if (coordinator.get_job(job_id) or {}).get("pid")
    ]
    assert running_pids

    cancelled = api.client.post(f"{HEADLESS_PREFIX}/batches/{batch_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert set(body["cancelled"]) == set(job_ids)

    for pid in running_pids:
        _wait_pid_gone(pid)

    detail = api.client.get(f"{HEADLESS_PREFIX}/batches/{batch_id}")
    assert detail.status_code == 200
    assert all(item["status"] == "CANCELLED" for item in detail.json()["items"])
    assert detail.json()["batch"]["status"] == "CANCELLED"


# ---------------------------------------------------------------- 5 Webhook


def test_webhook_success_retry_and_unreachable_target(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """终态回调：重试后成功投递；目标不可达不影响任务 ``SUCCEEDED``。"""
    receiver = _WebhookReceiver(fail_first=2)
    try:
        payload = _solve_payload(
            json_tables,
            sync=False,
            include_paths=False,
            webhook_url=receiver.url,
        )
        response = api.client.post(f"{HEADLESS_PREFIX}/no/solve", json=payload)
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]

        final = _wait_job_terminal(api.client, job_id)
        assert final["status"] == "SUCCEEDED"
        api.notifier.wait_idle(60.0)

        deliveries = api.notifier.deliveries(job_id)
        assert deliveries, "终态回调必须有投递留痕"
        assert deliveries[-1]["delivered"] is True
        assert len(deliveries[-1]["attempts"]) == 3
        assert len(receiver.requests) >= 3
        assert receiver.requests[-1]["event"] == "job.terminal"
        assert receiver.requests[-1]["job_id"] == job_id
        assert receiver.requests[-1]["status"] == "SUCCEEDED"
    finally:
        receiver.close()

    # 目标不可达：任务仍 SUCCEEDED，投递失败独立留痕
    unreachable = _solve_payload(
        json_tables,
        sync=False,
        include_paths=False,
        webhook_url="http://127.0.0.1:9/hook",
    )
    second = api.client.post(f"{HEADLESS_PREFIX}/no/solve", json=unreachable)
    assert second.status_code == 202, second.text
    second_id = second.json()["job_id"]
    final_second = _wait_job_terminal(api.client, second_id)
    assert final_second["status"] == "SUCCEEDED"
    api.notifier.wait_idle(60.0)

    failed_deliveries = api.notifier.deliveries(second_id)
    assert failed_deliveries, "目标不可达也必须留痕"
    assert failed_deliveries[-1]["delivered"] is False
    assert len(failed_deliveries[-1]["attempts"]) == 3
    assert api.client.get(f"{HEADLESS_PREFIX}/jobs/{second_id}").json()["job"]["status"] == "SUCCEEDED"


def test_webhook_rejects_non_http_scheme(api: _Api, json_tables: dict[str, list[dict[str, Any]]]) -> None:
    """非法回调地址（仅允许 http/https）→ 422，且不创建任务。"""
    payload = _solve_payload(
        json_tables, sync=False, include_paths=False, webhook_url="ftp://example.invalid/hook"
    )
    response = api.client.post(f"{HEADLESS_PREFIX}/no/solve", json=payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["error"] == "WEBHOOK_INVALID"
    assert api.client.get(f"{HEADLESS_PREFIX}/jobs").json()["count"] == 0


# ---------------------------------------------------------------- 6 既有 /api/* 零破坏


def test_existing_api_routes_untouched(api: _Api) -> None:
    """既有 ``/api/*`` 路由清单与前缀隔离不受影响，headless 只挂在 ``/api/v1/headless``。"""
    paths = {getattr(route, "path", "") for route in api.app.routes}

    assert "/api/health" in paths
    assert any(path.startswith("/api/projects") for path in paths)
    assert any(path.startswith("/api/sop") for path in paths)
    assert any(path.startswith("/api/runs") for path in paths)

    headless_paths = {path for path in paths if "headless" in path}
    assert headless_paths == {
        f"{HEADLESS_PREFIX}/validate",
        f"{HEADLESS_PREFIX}/no/solve",
        f"{HEADLESS_PREFIX}/batches",
        f"{HEADLESS_PREFIX}/batches/{{batch_id}}",
        f"{HEADLESS_PREFIX}/batches/{{batch_id}}/cancel",
        f"{HEADLESS_PREFIX}/jobs",
        f"{HEADLESS_PREFIX}/jobs/{{job_id}}",
        f"{HEADLESS_PREFIX}/jobs/{{job_id}}/cancel",
        f"{HEADLESS_PREFIX}/jobs/{{job_id}}/manifest",
        f"{HEADLESS_PREFIX}/jobs/{{job_id}}/result",
        f"{HEADLESS_PREFIX}/des/stress-test",  # 3.3 新增：DES 多 Replication 压测端点
        # 4.1-2 新增 6 条路由（5 个路径；PUT 与 GET 共用 /assumptions/{assumption_set_id}）
        f"{HEADLESS_PREFIX}/assumptions/validate",
        f"{HEADLESS_PREFIX}/assumptions/evaluate-gap",
        f"{HEADLESS_PREFIX}/assumptions/{{assumption_set_id}}",
        f"{HEADLESS_PREFIX}/assumptions/{{assumption_set_id}}/confirm",
        f"{HEADLESS_PREFIX}/assumptions/{{assumption_set_id}}/evaluate-gap",
        # 4.2-1 新增 1 条路由：GFA 候选点一键落库（只写 sites / site_facility_options，不写车道）
        f"{HEADLESS_PREFIX}/gfa/apply",
        # 4.2-2 新增 3 条路由：NO→DES 显式 overlay 一键压测 + job 结果转 AOP 缺口评估（无状态 / 有状态）
        f"{HEADLESS_PREFIX}/des/from-no",
        f"{HEADLESS_PREFIX}/assumptions/evaluate-gap-from-jobs",
        f"{HEADLESS_PREFIX}/assumptions/{{assumption_set_id}}/evaluate-gap-from-jobs",
        # 4.2-3 新增 2 条路由：无状态台账编译预览 + 三向经营权衡预设（均为计算型，无写库能力）
        f"{HEADLESS_PREFIX}/assumptions/compile",
        f"{HEADLESS_PREFIX}/assumptions/tradeoff-presets",
        # 4.3 新增 4 条路由：分权式 AI 质询（无状态 / 有状态）+ 高管决策简报（无状态 / 有状态）
        f"{HEADLESS_PREFIX}/governance/executive-review",
        f"{HEADLESS_PREFIX}/assumptions/{{assumption_set_id}}/executive-review",
        f"{HEADLESS_PREFIX}/briefs/executive",
        f"{HEADLESS_PREFIX}/assumptions/{{assumption_set_id}}/briefs/executive",
        # 4.4 新增 1 条只读路由：已导出简报文件下载（白名单文件名，零写库）
        f"{HEADLESS_PREFIX}/briefs/download",
    }
    assert all(path.startswith(HEADLESS_PREFIX) for path in headless_paths)

    health = api.client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    projects = api.client.get("/api/projects")
    assert projects.status_code == 200, projects.text


# ---------------------------------------------------------------- 7 4.1-2 假设台账与缺口评估


def _assumption_payload(project_id: str, scenario_id: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "assumption_set": {
            "project_id": project_id,
            "scenario_id": scenario_id,
            "assumption_set_id": "AS-1",
            "name": "2027 基准假设集",
        },
        "assumptions": [
            {
                "assumption_set_id": "AS-1",
                "assumption_type": "RAW_MATERIAL_PRICE",
                "scope": "GLOBAL",
                "target_id": "*",
                "multiplier": 1.15,
            }
        ],
        "aop_targets": [
            {"assumption_set_id": "AS-1", "metric": "revenue_cny", "target_value": 1000.0},
            {"assumption_set_id": "AS-1", "metric": "gross_profit_cny", "target_value": 200.0},
        ],
    }
    payload.update(overrides)
    return payload


_GAP_PLANS: list[dict[str, Any]] = [
    {
        "plan_id": "P1",
        "label": "基准方案",
        "revenue_cny": 1000.0,
        "gross_profit_cny": 180.0,
        "working_capital_cny": 300.0,
        "otif_p10": 0.82,
        "kpi_publishable": True,
    },
    {
        "plan_id": "P2",
        "label": "方案二",
        "revenue_cny": 1000.0,
        "gross_profit_cny": 150.0,
        "working_capital_cny": 240.0,
        "otif_p10": 0.88,
        "kpi_publishable": True,
    },
]


def test_assumption_validate_is_stateless_and_zero_error(api: _Api) -> None:
    """无状态沙盘校验：零 ERROR 放行并标注未确认；含 ERROR 一律 ``422``（带 ``skip_gate`` 仍阻断）。"""
    payload = _assumption_payload(api.project_id, api.scenario_id)
    ok = api.client.post(f"{HEADLESS_PREFIX}/assumptions/validate", json=payload)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["assumption_set_confirmed"] is False
    assert body["version_hash"]
    assert body["report"]["counts"]["ERROR"] == 0
    assert body["frames"]["assumptions"][0]["multiplier"] == 1.15

    bad_payload = _assumption_payload(
        api.project_id,
        api.scenario_id,
        aop_targets=[
            {"assumption_set_id": "AS-1", "metric": "otif_ratio", "target_value": 1.5},
        ],
    )
    for extra in ({}, {"skip_gate": True}, {"force": True}):
        blocked = api.client.post(
            f"{HEADLESS_PREFIX}/assumptions/validate", json={**bad_payload, **extra}
        )
        assert blocked.status_code == 422, blocked.text
        detail = blocked.json()["detail"]
        assert detail["error"] == "VALIDATION_ERROR"
        assert any(issue["code"] == "E_CONDITIONAL" for issue in detail["report"]["issues"])


def test_assumption_stateless_gap_marks_unconfirmed(api: _Api) -> None:
    """无状态缺口评估：显式标注 ``assumption_set_confirmed=false``，经营缺口不改写 ``kpi_publishable``。"""
    payload = _assumption_payload(api.project_id, api.scenario_id)
    response = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/evaluate-gap",
        json={**payload, "plans": _GAP_PLANS, "baseline_plan_id": "P1"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["assumption_set_confirmed"] is False
    assert any("assumption_set_confirmed=false" in note for note in body["notes"])
    cards = {card["plan_id"]: card for card in body["cards"]}
    assert cards["P1"]["gap_publishable"] is True
    assert cards["P1"]["kpi_publishable"] is True
    assert cards["P1"]["gross_profit_shortfall_cny"] == 20.0
    assert cards["P2"]["profit_delta_vs_baseline_cny"] == -30.0

    caliber = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/evaluate-gap",
        json={
            **payload,
            "plans": [
                {
                    **_GAP_PLANS[0],
                    "revenue_cny": 0.0,
                    "caliber_gaps": {"revenue_cny": "产品未配售价，收入归零"},
                }
            ],
        },
    )
    assert caliber.status_code == 200, caliber.text
    card = caliber.json()["cards"][0]
    assert card["gap_publishable"] is False
    assert "收入" in card["gap_gate_reason"]
    assert card["kpi_publishable"] is True


def test_assumption_put_confirm_and_stateful_gate(api: _Api) -> None:
    """有状态假设集：未确认 ``409 NOT_CONFIRMED`` → 确认放行 → 确认后修改 ``409 DATA_CHANGED``。"""
    payload = _assumption_payload(api.project_id, api.scenario_id)
    scope = {"project_id": api.project_id, "scenario_id": api.scenario_id}

    put = api.client.put(f"{HEADLESS_PREFIX}/assumptions/AS-1", json={**payload, **scope})
    assert put.status_code == 200, put.text
    assert put.json()["gate"]["reason_code"] == "NOT_CONFIRMED"
    assert put.json()["gate"]["status_code"] == 409

    gap_body = {**scope, "plans": _GAP_PLANS, "baseline_plan_id": "P1"}
    blocked = api.client.post(f"{HEADLESS_PREFIX}/assumptions/AS-1/evaluate-gap", json=gap_body)
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["reason_code"] == "NOT_CONFIRMED"

    # 无任何强制绕过开关
    bypass = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/AS-1/evaluate-gap",
        json={**gap_body, "skip_gate": True, "force": True, "assumption_set_confirmed": True},
    )
    assert bypass.status_code == 409, bypass.text

    confirm = api.client.post(f"{HEADLESS_PREFIX}/assumptions/AS-1/confirm", json=scope)
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["gate"]["passed"] is True

    evaluated = api.client.post(f"{HEADLESS_PREFIX}/assumptions/AS-1/evaluate-gap", json=gap_body)
    assert evaluated.status_code == 200, evaluated.text
    assert evaluated.json()["assumption_set_confirmed"] is True

    detail = api.client.get(f"{HEADLESS_PREFIX}/assumptions/AS-1", params=scope)
    assert detail.status_code == 200, detail.text
    assert detail.json()["gate"]["passed"] is True
    assert detail.json()["frames"]["aop_targets"]

    changed = _assumption_payload(api.project_id, api.scenario_id)
    changed["assumptions"][0]["multiplier"] = 1.4
    assert (
        api.client.put(f"{HEADLESS_PREFIX}/assumptions/AS-1", json={**changed, **scope}).status_code
        == 200
    )

    stale = api.client.post(f"{HEADLESS_PREFIX}/assumptions/AS-1/evaluate-gap", json=gap_body)
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["reason_code"] == "DATA_CHANGED"

    missing = api.client.get(f"{HEADLESS_PREFIX}/assumptions/AS-404", params=scope)
    assert missing.status_code == 404
    assert missing.json()["detail"]["error"] == "ASSUMPTION_SET_NOT_FOUND"


def test_batches_enforce_assumption_gate_when_provided(api: _Api) -> None:
    """``/batches`` 给出 ``assumption_set_id`` 即强制假设集门禁（缺省时既有契约不变）。"""
    payload = _assumption_payload(api.project_id, api.scenario_id)
    scope = {"project_id": api.project_id, "scenario_id": api.scenario_id}
    assert (
        api.client.put(f"{HEADLESS_PREFIX}/assumptions/AS-1", json={**payload, **scope}).status_code
        == 200
    )

    body = {
        "project_id": api.project_id,
        "scenario_id": api.scenario_id,
        "level": "L0",
        "variants": [{"variant_id": "v1"}],
        "assumption_set_id": "AS-1",
    }
    blocked = api.client.post(f"{HEADLESS_PREFIX}/batches", json=body)
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["reason_code"] == "NOT_CONFIRMED"

    unknown = api.client.post(f"{HEADLESS_PREFIX}/batches", json={**body, "assumption_set_id": "AS-404"})
    assert unknown.status_code == 404


# ---------------------------------------------------------------- 8 4.2-1 GFA 一键入口


def test_gfa_apply_dry_run_then_write_and_run_gate(api: _Api) -> None:
    """``/gfa/apply``：dry_run 只出计划与待补车道清单；正式落库写两张表且绝不写车道。"""
    payload = {
        "project_id": api.project_id,
        "scenario_id": api.scenario_id,
        "gfa": {"k_facilities": 1, "routing_mode": "haversine"},
        "dry_run": True,
    }
    dry = api.client.post(f"{HEADLESS_PREFIX}/gfa/apply", json=payload)
    assert dry.status_code == 200, dry.text
    dry_body = dry.json()
    assert dry_body["applied"] is False
    assert dry_body["writes"] == {}
    assert dry_body["plan"]["new_site_count"] >= 1
    assert dry_body["lane_gap"]["lanes_complete"] is False
    assert dry_body["lane_gap"]["error_code"] == "GFA_LANES_MISSING"
    assert dry_body["lane_gap"]["missing_lane_count"] == len(dry_body["lane_gap"]["missing_lanes"])

    applied = api.client.post(f"{HEADLESS_PREFIX}/gfa/apply", json={**payload, "dry_run": False})
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["applied"] is True
    assert set(body["writes"]) == {"sites", "site_facility_options"}
    assert body["requires_reconfirm"] is True
    assert body["run_gate_after"]["reason_code"] == "DATA_CHANGED"
    assert body["lane_gap"]["blocking_for_no_run"] is True

    # 落库后输入版本已变化：再次写入被运行门禁阻断（零绕过）
    again = api.client.post(f"{HEADLESS_PREFIX}/gfa/apply", json={**payload, "dry_run": False})
    assert again.status_code == 409

    # 作用域缺失 → 422
    missing = api.client.post(f"{HEADLESS_PREFIX}/gfa/apply", json={"gfa": {}})
    assert missing.status_code == 422
    assert missing.json()["detail"]["error"] == "SCOPE_REQUIRED"


# ---------------------------------------------------------------- 9 4.2-2 NO→DES 桥接与 job→缺口闭环

_DES_CONFIG: dict[str, Any] = {"enable_disruptions": False, "record_traces": False}
_SOLVE_CONFIG: dict[str, Any] = {"period_days": 30, "num_periods": 6, "time_limit_seconds": 60.0}


def _solved_no_job(api: _Api, json_tables: dict[str, list[dict[str, Any]]]) -> str:
    """真实跑一个已解 NO 任务（无状态输入 + 全路径 4 视图），返回 ``job_id``。"""
    response = api.client.post(
        f"{HEADLESS_PREFIX}/no/solve",
        json=_solve_payload(json_tables, level="L0", include_paths=True, sync=True),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["job"]["status"] == "SUCCEEDED"
    assert body["result"]["solve_status"] == "OPTIMAL"
    return str(body["job"]["job_id"])


def _stress_des_from_no(api: _Api, no_job_id: str, **overrides: Any) -> Any:
    payload: dict[str, Any] = {
        "no_job_id": no_job_id,
        "replications": 2,
        "seed": 42,
        "des_config": _DES_CONFIG,
        "sync": True,
    }
    payload.update(overrides)
    return api.client.post(f"{HEADLESS_PREFIX}/des/from-no", json=payload)


def test_des_from_no_dry_run_then_stress_with_audit_artifacts(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """``/des/from-no``：dry_run 只出显式 overlay 与校验；正式跑产出 OTIF/TTR 带与 ``des_overlay.json``。"""
    no_job_id = _solved_no_job(api, json_tables)

    dry = api.client.post(
        f"{HEADLESS_PREFIX}/des/from-no", json={"no_job_id": no_job_id, "dry_run": True}
    )
    assert dry.status_code == 200, dry.text
    body = dry.json()
    assert body["dry_run"] is True
    overlay = body["overlay"]
    assert overlay["overlay_version"] == "4.2-2.1"
    # bm_t1 无 facility_open_close 明细：显式标注「无状态来源 + 常开」，绝不静默
    assert overlay["state_source"] == "none"
    assert overlay["excluded_site_ids"] == []
    assert {item["reason_code"] for item in overlay["decisions"]} == {
        "NO_STATE_ABSENT_ALWAYS_OPEN"
    }
    validation = body["validation"]
    assert validation["checks"] == {
        "lane_registered": True,
        "demand_reachable": True,
        "site_connectivity": True,
    }
    assert len(validation["sites_kept"]) == validation["sites_total"]
    assert validation["missing_lanes"] == 0
    assert validation["unreachable_demands"] == 0
    assert validation["lanes_in_network"] == validation["lanes_declared"]
    # dry_run 不提交任何任务
    assert api.client.get(f"{HEADLESS_PREFIX}/jobs").json()["count"] == 1

    stressed = _stress_des_from_no(api, no_job_id)
    assert stressed.status_code == 200, stressed.text
    result_body = stressed.json()
    des_job_id = str(result_body["job"]["job_id"])
    assert result_body["job"]["status"] == "SUCCEEDED"
    summary = result_body["result"]["summary"]
    assert set(summary["otif_band"]) == {"mean", "p10", "p50", "p90"}
    assert {"mean_days", "p50_days", "p90_days", "max_days", "trigger_rate"} <= set(
        summary["ttr_band"]
    )
    assert summary["n_replications"] == 2

    overlay_block = summary["des_overlay"]
    assert overlay_block["source"]["no_job_id"] == no_job_id
    assert overlay_block["source"]["iteration"] is None
    assert overlay_block["des_overlay"]["excluded_site_ids"] == []

    manifest = api.client.get(f"{HEADLESS_PREFIX}/jobs/{des_job_id}/manifest")
    assert manifest.status_code == 200, manifest.text
    manifest_body = manifest.json()
    assert manifest_body["job_type"] == "DES_STRESS"
    assert manifest_body["status"] == "SUCCEEDED"
    assert any(item["path"] == "des_overlay.json" for item in manifest_body["artifact_files"])

    # DES 任务不能当作 NO 方案来源（fail-closed）
    wrong_type = api.client.post(
        f"{HEADLESS_PREFIX}/des/from-no", json={"no_job_id": des_job_id, "dry_run": True}
    )
    assert wrong_type.status_code == 422, wrong_type.text
    assert wrong_type.json()["detail"]["error"] == "NO_JOB_TYPE_INVALID"


def test_des_from_no_guards_are_fail_closed(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """``/des/from-no`` 前置校验：缺 / 未知 job、非法 iteration、未成功任务一律显式拒绝。"""
    no_job_id = _solved_no_job(api, json_tables)

    missing = api.client.post(f"{HEADLESS_PREFIX}/des/from-no", json={})
    assert missing.status_code == 422, missing.text
    assert missing.json()["detail"]["error"] == "NO_JOB_ID_REQUIRED"

    unknown = api.client.post(
        f"{HEADLESS_PREFIX}/des/from-no", json={"no_job_id": "JOB-NOT-EXIST"}
    )
    assert unknown.status_code == 404, unknown.text
    assert unknown.json()["detail"]["error"] == "JOB_NOT_FOUND"

    bad_iteration = api.client.post(
        f"{HEADLESS_PREFIX}/des/from-no",
        json={"no_job_id": no_job_id, "iteration": "abc", "dry_run": True},
    )
    assert bad_iteration.status_code == 422, bad_iteration.text
    assert bad_iteration.json()["detail"]["error"] == "DES_FROM_NO_INVALID"

    pool = api.client.post(
        f"{HEADLESS_PREFIX}/des/from-no",
        json={"no_job_id": no_job_id, "iteration": 2, "dry_run": True},
    )
    assert pool.status_code == 422, pool.text
    assert pool.json()["detail"]["error"] == "NO_POOL_ITERATION_NOT_FOUND"

    # 未成功结束的 NO 任务：协调器直接登记一个必然失败的输入，再走端点
    failed_row = api.coordinator.submit_job(
        {
            "job_type": "NO_SOLVE",
            "level": "L0",
            "input": {"case_dir": str(Path(api.cfg.runs_dir) / "case-not-exist")},
            "config": _SOLVE_CONFIG,
        },
        job_type="NO_SOLVE",
        timeout_seconds=120.0,
    )
    failed_id = str(failed_row["job_id"])
    final = api.coordinator.wait_for(failed_id, timeout_seconds=300.0)
    assert final["status"] == "FAILED", final

    unsolved = api.client.post(
        f"{HEADLESS_PREFIX}/des/from-no", json={"no_job_id": failed_id, "dry_run": True}
    )
    assert unsolved.status_code == 409, unsolved.text
    assert unsolved.json()["detail"]["error"] == "NO_JOB_NOT_SUCCEEDED"


def test_gap_from_jobs_stateless_and_stateful_gates(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """job → ``PlanFinancials`` → ``evaluate_financial_gap``：口径残缺只阻断缺口发布，不改 KPI 门禁。"""
    no_job_id = _solved_no_job(api, json_tables)
    stressed = _stress_des_from_no(api, no_job_id)
    assert stressed.status_code == 200, stressed.text
    des_job_id = str(stressed.json()["job"]["job_id"])

    payload = _assumption_payload(api.project_id, api.scenario_id)
    scope = {"project_id": api.project_id, "scenario_id": api.scenario_id}
    bridged = {**payload, "plans": [{"no_job_id": no_job_id, "des_job_id": des_job_id}]}

    response = api.client.post(f"{HEADLESS_PREFIX}/assumptions/evaluate-gap-from-jobs", json=bridged)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["assumption_set_confirmed"] is False
    assert body["plan_sources"][0]["no_job_id"] == no_job_id
    assert body["plan_sources"][0]["des_job_id"] == des_job_id
    plan = body["plans"][0]
    assert plan["plan_id"] == no_job_id
    assert plan["otif_p50"] is not None
    assert plan["ttr_p90_days"] is not None
    assert plan["kpi_publishable"] is True
    card = body["cards"][0]
    # bm_t1 无 revenue 明细：收入口径残缺只走 gap_publishable / gap_gate_reason
    assert card["kpi_publishable"] is True
    assert card["gap_publishable"] is False
    assert "口径残缺" in card["gap_gate_reason"]
    assert "warnings" not in body

    plain = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/evaluate-gap-from-jobs",
        json={**payload, "plans": [{"no_job_id": no_job_id}]},
    )
    assert plain.status_code == 200, plain.text
    assert any("OTIF 口径残缺" in item for item in plain.json()["warnings"])

    for plans, error_code in (
        ([], "PLAN_SPEC_INVALID"),
        ([{"no_job_id": no_job_id, "unknown_field": 1}], "PLAN_SPEC_INVALID"),
        ([{"no_job_id": no_job_id, "des_job_id": no_job_id}], "DES_JOB_INVALID"),
    ):
        bad = api.client.post(
            f"{HEADLESS_PREFIX}/assumptions/evaluate-gap-from-jobs",
            json={**payload, "plans": plans},
        )
        assert bad.status_code == 422, bad.text
        assert bad.json()["detail"]["error"] == error_code

    unknown_job = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/evaluate-gap-from-jobs",
        json={**payload, "plans": [{"no_job_id": "JOB-NOT-EXIST"}]},
    )
    assert unknown_job.status_code == 404, unknown_job.text
    assert unknown_job.json()["detail"]["error"] == "JOB_NOT_FOUND"

    # 有状态入口：未确认 409 → 确认放行；无状态输入的 job 一律 422 PLAN_SCOPE_MISMATCH
    put = api.client.put(f"{HEADLESS_PREFIX}/assumptions/AS-1", json={**payload, **scope})
    assert put.status_code == 200, put.text

    blocked = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/AS-1/evaluate-gap-from-jobs",
        json={**scope, "plans": [{"no_job_id": no_job_id}]},
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["reason_code"] == "NOT_CONFIRMED"

    confirm = api.client.post(f"{HEADLESS_PREFIX}/assumptions/AS-1/confirm", json=scope)
    assert confirm.status_code == 200, confirm.text

    mismatch = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/AS-1/evaluate-gap-from-jobs",
        json={**scope, "plans": [{"no_job_id": no_job_id}]},
    )
    assert mismatch.status_code == 422, mismatch.text
    assert mismatch.json()["detail"]["error"] == "PLAN_SCOPE_MISMATCH"

    batch = api.client.post(
        f"{HEADLESS_PREFIX}/batches",
        json={
            **scope,
            "level": "L0",
            "config": _SOLVE_CONFIG,
            "variants": [{"variant_id": "v1"}],
            "include_paths": True,
        },
    )
    assert batch.status_code == 202, batch.text
    stateful_job_id = str(batch.json()["jobs"][0])
    final = _wait_job_terminal(api.client, stateful_job_id)
    assert final["status"] == "SUCCEEDED", final

    stateful = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/AS-1/evaluate-gap-from-jobs",
        json={**scope, "plans": [{"no_job_id": stateful_job_id}]},
    )
    assert stateful.status_code == 200, stateful.text
    stateful_body = stateful.json()
    assert stateful_body["assumption_set_confirmed"] is True
    assert stateful_body["plan_sources"][0]["no_job_id"] == stateful_job_id
    assert stateful_body["cards"][0]["kpi_publishable"] is True


# ---------------------------------------------------------------- 10 4.2-3 台账编译与驱动求解


def _ledger_payload(project_id: str, scenario_id: str, **overrides: Any) -> dict[str, Any]:
    """4.2-3 全类型台账载荷（需求增减 + 站点取舍 + WACC / 目标模式 + AOP 目标）。"""
    payload: dict[str, Any] = {
        "assumption_set": {
            "project_id": project_id,
            "scenario_id": scenario_id,
            "assumption_set_id": "AS-423",
            "name": "4.2-3 高管假设集",
        },
        "assumptions": [
            {
                "assumption_set_id": "AS-423",
                "assumption_type": "DEMAND_CHANGE",
                "scope": "GLOBAL",
                "target_id": "*",
                "multiplier": 1.5,
            }
        ],
        "site_states": [
            {
                "assumption_set_id": "AS-423",
                "site_id": "DC_01",
                "inclusion_type": "CONSIDER",
                "initially_open": False,
            }
        ],
        "run_params": [
            {
                "assumption_set_id": "AS-423",
                "wacc_annual_rate": 0.0,
                "objective_mode": "MIN_COST",
            }
        ],
        "aop_targets": [
            {"assumption_set_id": "AS-423", "metric": "revenue_cny", "target_value": 1000.0}
        ],
    }
    payload.update(overrides)
    return payload


def test_assumptions_compile_preview_is_stateless_and_fail_closed(api: _Api) -> None:
    """``/assumptions/compile``：零 DB / 零求解预览；冲突与非法值一律 ``422``（无绕过开关）。"""
    payload = _ledger_payload(api.project_id, api.scenario_id)
    response = api.client.post(f"{HEADLESS_PREFIX}/assumptions/compile", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["assumption_set_confirmed"] is False
    assert body["version_hash"] if "version_hash" in body else body["assumption_version_hash"]
    assert body["variant"] == {
        "demand_multiplier": 1.5,
        "candidate_site_states": {"DC_01": "CONSIDER"},
        "initially_open": {"DC_01": False},
    }
    # WACC 0.0 / MIN_COST 等于默认值 → 零覆盖（零变更恒等），但留痕可审计
    assert body["config"] == {}
    effects = {item["effect"] for item in body["applied_assumptions"]}
    assert effects == {"APPLIED", "IDENTITY"}
    assert body["merge_conflicts"] == []

    # 预览合并：变体同字段胜出台账，逐条留痕
    merged = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/compile",
        json={**payload, "variant": {"variant_id": "v1", "demand_multiplier": 1.2}},
    )
    assert merged.status_code == 200, merged.text
    merged_body = merged.json()
    assert merged_body["variant"]["demand_multiplier"] == 1.2
    assert [item["field"] for item in merged_body["merge_conflicts"]] == ["demand_multiplier"]
    assert merged_body["merge_conflicts"][0]["winner"] == "VARIANT"

    # 未知变体字段 / 矛盾条目 / 类型↔作用域错配一律 422
    unknown = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/compile",
        json={**payload, "variant": {"unknown_field": 1}},
    )
    assert unknown.status_code == 422, unknown.text
    assert unknown.json()["detail"]["error"] == "VARIANT_INVALID"

    conflict = _ledger_payload(api.project_id, api.scenario_id)
    conflict["site_states"] = [
        {"assumption_set_id": "AS-423", "site_id": "DC_01", "inclusion_type": "INCLUDE"},
        {"assumption_set_id": "AS-423", "site_id": "DC_01", "inclusion_type": "EXCLUDE"},
    ]
    blocked = api.client.post(f"{HEADLESS_PREFIX}/assumptions/compile", json=conflict)
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["detail"]["error"] in {"VALIDATION_ERROR", "ASSUMPTION_COMPILE_ERROR"}

    mismatch = _ledger_payload(api.project_id, api.scenario_id)
    mismatch["assumptions"] = [
        {
            "assumption_set_id": "AS-423",
            "assumption_type": "TARIFF_RATE",
            "scope": "BY_RAW_SKU",
            "target_id": "RM-01",
            "multiplier": 1.1,
        }
    ]
    bad_pair = api.client.post(f"{HEADLESS_PREFIX}/assumptions/compile", json=mismatch)
    assert bad_pair.status_code == 422, bad_pair.text


def test_tradeoff_presets_require_explicit_numeric_slots(api: _Api) -> None:
    """``/assumptions/tradeoff-presets``：未给参数只返回描述与必填槽位；缺参 / 非法值 ``422``。"""
    described = api.client.post(f"{HEADLESS_PREFIX}/assumptions/tradeoff-presets", json={})
    assert described.status_code == 200, described.text
    presets = {item["preset_id"]: item for item in described.json()["presets"]}
    assert set(presets) == {"PROFIT_FIRST", "CASH_FIRST", "DELIVERY_RESILIENCE"}
    assert presets["CASH_FIRST"]["pending_params"] == ["wacc_annual_rate"]
    assert presets["CASH_FIRST"]["config"]["wacc_annual_rate"] is None
    assert described.json()["variants"] == []

    materialized = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/tradeoff-presets",
        json={"params": {"wacc_annual_rate": 0.08, "min_service_level": 0.95}},
    )
    assert materialized.status_code == 200, materialized.text
    variants = materialized.json()["variants"]
    assert [item["variant_id"] for item in variants] == [
        "tradeoff_profit_first",
        "tradeoff_cash_first",
        "tradeoff_delivery_resilience",
    ]
    assert variants[1]["config"]["wacc_annual_rate"] == 0.08

    for params in ({}, {"wacc_annual_rate": 0.08}, {"wacc_annual_rate": 0.0, "min_service_level": 0.9}):
        missing = api.client.post(
            f"{HEADLESS_PREFIX}/assumptions/tradeoff-presets", json={"params": params}
        )
        assert missing.status_code == 422, missing.text
        assert missing.json()["detail"]["error"] == "ASSUMPTION_COMPILE_ERROR"


def test_ledger_drives_batches_and_leaves_version_hash_trail(api: _Api) -> None:
    """台账真实驱动 ``/batches``：目标值随台账变化，``result.json`` 带版本哈希与逐条留痕。"""
    scope = {"project_id": api.project_id, "scenario_id": api.scenario_id}
    base_body = {
        **scope,
        "level": "L0",
        "config": _SOLVE_CONFIG,
        "include_paths": False,
    }

    baseline = api.client.post(
        f"{HEADLESS_PREFIX}/batches", json={**base_body, "variants": [{"variant_id": "base"}]}
    )
    assert baseline.status_code == 202, baseline.text
    baseline_job = _wait_job_terminal(api.client, str(baseline.json()["jobs"][0]))
    assert baseline_job["status"] == "SUCCEEDED", baseline_job
    baseline_result = api.client.get(
        f"{HEADLESS_PREFIX}/jobs/{baseline_job['job_id']}/result"
    ).json()["result"]
    # 未传 assumption_set_id → 与既有行为完全一致（不产生任何 assumption 键）
    assert "assumption_set_id" not in baseline_result
    assert "applied_assumptions" not in baseline_result

    payload = _ledger_payload(api.project_id, api.scenario_id)
    put = api.client.put(f"{HEADLESS_PREFIX}/assumptions/AS-423", json={**payload, **scope})
    assert put.status_code == 200, put.text
    assert put.json()["saved"]["site_states"] == 1
    assert put.json()["saved"]["run_params"] == 1

    blocked = api.client.post(
        f"{HEADLESS_PREFIX}/batches",
        json={**base_body, "variants": [{"variant_id": "v1"}], "assumption_set_id": "AS-423"},
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["reason_code"] == "NOT_CONFIRMED"

    confirm = api.client.post(f"{HEADLESS_PREFIX}/assumptions/AS-423/confirm", json=scope)
    assert confirm.status_code == 200, confirm.text
    version_hash = confirm.json()["gate"]["version_hash"]

    driven = api.client.post(
        f"{HEADLESS_PREFIX}/batches",
        json={**base_body, "variants": [{"variant_id": "v1"}], "assumption_set_id": "AS-423"},
    )
    assert driven.status_code == 202, driven.text
    driven_job = _wait_job_terminal(api.client, str(driven.json()["jobs"][0]))
    assert driven_job["status"] == "SUCCEEDED", driven_job
    driven_result = api.client.get(
        f"{HEADLESS_PREFIX}/jobs/{driven_job['job_id']}/result"
    ).json()["result"]

    assert driven_result["assumption_set_id"] == "AS-423"
    assert driven_result["assumption_version_hash"] == version_hash
    assert driven_result["assumption_set_confirmed"] is True
    applied = {item["field"]: item for item in driven_result["applied_assumptions"]}
    assert applied["demand_multiplier"]["value"] == 1.5
    assert applied["candidate_site_states"]["value"] == "CONSIDER"
    assert driven_result["assumption_merge_conflicts"] == []
    # 台账真实改变求解输入 → 目标值与基线不同
    assert driven_result["objective_total"] != baseline_result["objective_total"]
    assert driven_result["variant"]["demand_multiplier"] == 1.5

    # 变体同字段覆盖台账底座（策略叠加），冲突逐条留痕
    overlay = api.client.post(
        f"{HEADLESS_PREFIX}/batches",
        json={
            **base_body,
            "variants": [{"variant_id": "v2", "demand_multiplier": 1.2}],
            "assumption_set_id": "AS-423",
        },
    )
    assert overlay.status_code == 202, overlay.text
    overlay_job = _wait_job_terminal(api.client, str(overlay.json()["jobs"][0]))
    assert overlay_job["status"] == "SUCCEEDED", overlay_job
    overlay_result = api.client.get(
        f"{HEADLESS_PREFIX}/jobs/{overlay_job['job_id']}/result"
    ).json()["result"]
    conflicts = overlay_result["assumption_merge_conflicts"]
    assert [item["field"] for item in conflicts] == ["demand_multiplier"]
    assert conflicts[0]["winner"] == "VARIANT"
    assert conflicts[0]["ledger_value"] == 1.5
    assert overlay_result["variant"]["demand_multiplier"] == 1.2

    # 确认后改动台账 → DATA_CHANGED 拦住下一次批跑（零绕过）
    changed = _ledger_payload(api.project_id, api.scenario_id)
    changed["assumptions"][0]["multiplier"] = 1.6
    assert (
        api.client.put(f"{HEADLESS_PREFIX}/assumptions/AS-423", json={**changed, **scope}).status_code
        == 200
    )
    stale = api.client.post(
        f"{HEADLESS_PREFIX}/batches",
        json={
            **base_body,
            "variants": [{"variant_id": "v3"}],
            "assumption_set_id": "AS-423",
            "skip_gate": True,
            "force": True,
        },
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["reason_code"] == "DATA_CHANGED"


def test_no_solve_accepts_inline_ledger_and_marks_unconfirmed(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """无状态沙盘：``/no/solve`` 内联台账（不要求入库确认），结果显式标注未确认。"""
    payload = _solve_payload(json_tables, level="L0", include_paths=False, sync=True)
    plain = api.client.post(f"{HEADLESS_PREFIX}/no/solve", json=payload)
    assert plain.status_code == 200, plain.text
    plain_result = plain.json()["result"]
    assert "assumption_set_id" not in plain_result

    ledger = _ledger_payload(api.project_id, api.scenario_id)
    ledger["site_states"] = []
    ledger["run_params"] = []
    driven = api.client.post(
        f"{HEADLESS_PREFIX}/no/solve", json={**payload, "assumption_ledger": ledger}
    )
    assert driven.status_code == 200, driven.text
    result = driven.json()["result"]
    assert result["assumption_set_id"] == "AS-423"
    assert result["assumption_set_confirmed"] is False
    assert result["assumption_version_hash"]
    assert result["variant"]["demand_multiplier"] == 1.5
    assert result["objective_total"] != plain_result["objective_total"]

    # 非法内联台账 → 422（不静默忽略）
    bad = _ledger_payload(api.project_id, api.scenario_id)
    bad["assumptions"][0]["multiplier"] = 0.0
    rejected = api.client.post(
        f"{HEADLESS_PREFIX}/no/solve", json={**payload, "assumption_ledger": bad}
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["detail"]["error"] in {"VALIDATION_ERROR", "ASSUMPTION_COMPILE_ERROR"}

    not_object = api.client.post(
        f"{HEADLESS_PREFIX}/no/solve", json={**payload, "assumption_ledger": "nope"}
    )
    assert not_object.status_code == 422, not_object.text
    assert not_object.json()["detail"]["error"] == "ASSUMPTION_PAYLOAD_INVALID"


# ---------------------------------------------------------------- 11 4.3 分权质询与高管决策简报


def _executive_gap_from_jobs(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> tuple[dict[str, Any], str, str]:
    """真实跑 NO job + NO→DES 压测 job，再走 4.2-2 缺口评估得到显式缺口报告。"""
    no_job_id = _solved_no_job(api, json_tables)
    stressed = _stress_des_from_no(api, no_job_id)
    assert stressed.status_code == 200, stressed.text
    des_job_id = str(stressed.json()["job"]["job_id"])
    payload = _assumption_payload(api.project_id, api.scenario_id)
    response = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/evaluate-gap-from-jobs",
        json={**payload, "plans": [{"no_job_id": no_job_id, "des_job_id": des_job_id}]},
    )
    assert response.status_code == 200, response.text
    return response.json(), no_job_id, des_job_id


def test_executive_review_stateless_is_draft_and_challenges_unpublishable(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """无状态高管质询：强制草稿态 + 不可发布门禁醒目 + 四角色隔离审计 + 只质询不硬否决。"""
    gap_body, _no_job_id, _des_job_id = _executive_gap_from_jobs(api, json_tables)
    plan_id = str(gap_body["plans"][0]["plan_id"])

    review = api.client.post(
        f"{HEADLESS_PREFIX}/governance/executive-review",
        json={
            "gap_report": gap_body,
            "plans": gap_body["plans"],
            "assumption": {
                "assumption_set_id": "AS-SANDBOX",
                "name": "沙盘假设集",
                "version_hash": "sandbox-v1",
                "confirmed": True,  # 输入声称已确认，无状态入口仍强制草稿态
                "applied_assumptions": [
                    {
                        "assumption_type": "DEMAND_CHANGE",
                        "scope": "GLOBAL",
                        "target_id": "*",
                        "field": "demand_multiplier",
                        "value": 1.6,
                        "effect": "APPLIED",
                        "source_table": "business_assumptions",
                        "note": "",
                    }
                ],
                "merge_conflicts": [],
            },
            "plan_evidence": {
                plan_id: {
                    "des_attached": True,
                    "no_service_level": 0.99,
                    "des_overlay": {
                        "included_site_ids": ["DC_01"],
                        "excluded_site_ids": ["DC_02"],
                    },
                }
            },
        },
    )
    assert review.status_code == 200, review.text
    body = review.json()
    assert body["draft"] is True
    assert body["assumption_set_confirmed"] is False
    assert body["source_assumption_confirmed"] is False
    assert body["gate_summary"]["gate_status"] == "CHALLENGE_REQUIRED"
    assert body["mandatory_challenges"]
    assert {audit["role_id"] for audit in body["isolation_audits"]} == {
        "knowledge_expander",
        "anomaly_diagnoser",
        "compliance_auditor",
        "premise_falsifier",
    }
    assert all(audit["slice_sha256"] for audit in body["isolation_audits"])

    checks = {item["rule_id"]: item for item in body["compliance_checks"]}
    assert checks["COMP_ASSUMPTION_CONFIRMED"]["status"] == "CHALLENGE"
    # bm_t1 无 revenue 明细 → 缺口结论不可发布，必须醒目质询
    assert checks["COMP_GAP_PUBLISHABLE"]["status"] == "CHALLENGE"
    assert checks["COMP_DES_EVIDENCE"]["status"] == "PASS"
    premise_ids = {item["challenge_id"] for item in body["premise_challenges"]}
    assert {"PREM_DRAFT_LEDGER", "PREM_EXTREME_MULTIPLIER", "PREM_SINGLE_POINT_CLOSURE"} <= premise_ids
    assert "硬否决" in body["gate_summary"]["non_veto_statement"]
    assert "不修改" in body["no_mutation_statement"]

    missing = api.client.post(f"{HEADLESS_PREFIX}/governance/executive-review", json={})
    assert missing.status_code == 422, missing.text
    assert missing.json()["detail"]["error"] == "EXECUTIVE_GAP_REPORT_REQUIRED"

    bad_thresholds = api.client.post(
        f"{HEADLESS_PREFIX}/governance/executive-review",
        json={"gap_report": gap_body, "thresholds": {"min_otif_p10": 1.5}},
    )
    assert bad_thresholds.status_code == 422, bad_thresholds.text
    assert bad_thresholds.json()["detail"]["error"] == "EXECUTIVE_THRESHOLDS_INVALID"


def test_executive_brief_stateless_exports_json_html_and_xlsx(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """无状态高管简报：三种格式均可导出，草稿态与双门禁醒目呈现。"""
    gap_body, _no_job_id, _des_job_id = _executive_gap_from_jobs(api, json_tables)
    base = {"gap_report": gap_body, "plans": gap_body["plans"]}

    for fmt in ("json", "html", "xlsx"):
        response = api.client.post(f"{HEADLESS_PREFIX}/briefs/executive", json={**base, "fmt": fmt})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["draft"] is True
        assert body["assumption_set_confirmed"] is False
        assert body["brief"]["plan_cards"]
        assert body["brief"]["dual_gates"]["separation_statement"]
        if fmt == "json":
            assert body["artifacts"] == []
        else:
            artifact = body["artifacts"][0]
            assert artifact["format"] == fmt
            path = Path(artifact["path"])
            assert path.is_file()
            assert path.suffix == f".{fmt}"
            assert artifact["bytes"] > 0
        if fmt == "html":
            assert body["html"].startswith("<!DOCTYPE html>")
            assert "草稿态" in body["html"]
            assert "双门禁" in body["html"]
            assert "不可发布" in body["html"]
            assert "分权式 AI 质询" in body["html"]

    bad = api.client.post(f"{HEADLESS_PREFIX}/briefs/executive", json={**base, "fmt": "pdf"})
    assert bad.status_code == 422, bad.text
    assert bad.json()["detail"]["error"] == "BRIEF_FORMAT_INVALID"


def test_executive_review_and_brief_stateful_enforce_confirmation_gate(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """有状态正式口径：未确认 409；确认后 job 闭环出质询与简报（带版本哈希留痕）。"""
    payload = _assumption_payload(api.project_id, api.scenario_id)
    scope = {"project_id": api.project_id, "scenario_id": api.scenario_id}
    put = api.client.put(f"{HEADLESS_PREFIX}/assumptions/AS-1", json={**payload, **scope})
    assert put.status_code == 200, put.text

    blocked = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/AS-1/executive-review",
        json={**scope, "plans": [{"no_job_id": "JOB-NOT-EXIST"}]},
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["reason_code"] == "NOT_CONFIRMED"

    confirm = api.client.post(f"{HEADLESS_PREFIX}/assumptions/AS-1/confirm", json=scope)
    assert confirm.status_code == 200, confirm.text

    batch = api.client.post(
        f"{HEADLESS_PREFIX}/batches",
        json={
            **scope,
            "level": "L0",
            "config": _SOLVE_CONFIG,
            "variants": [{"variant_id": "v1"}],
            "include_paths": True,
        },
    )
    assert batch.status_code == 202, batch.text
    job_id = str(batch.json()["jobs"][0])
    final = _wait_job_terminal(api.client, job_id)
    assert final["status"] == "SUCCEEDED", final

    review = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/AS-1/executive-review",
        json={**scope, "plans": [{"no_job_id": job_id}]},
    )
    assert review.status_code == 200, review.text
    body = review.json()
    assert body["assumption_set_confirmed"] is True
    assert body["draft"] is False
    assert body["version_hash"]
    assert body["gate"]["passed"] is True
    checks = {item["rule_id"]: item for item in body["compliance_checks"]}
    # 未附带 DES 压测 → 仅 NO 服务率代理，必须列为必答质询
    assert checks["COMP_DES_EVIDENCE"]["status"] == "CHALLENGE"
    assert "PREM_PROXY_OTIF" in {item["challenge_id"] for item in body["premise_challenges"]}

    brief = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/AS-1/briefs/executive",
        json={**scope, "plans": [{"no_job_id": job_id}], "fmt": "html"},
    )
    assert brief.status_code == 200, brief.text
    brief_body = brief.json()
    assert brief_body["draft"] is False
    assert brief_body["assumption_set_confirmed"] is True
    assert brief_body["version_hash"] == body["version_hash"]
    assert brief_body["brief"]["assumption_summary"]["version_hash"] == body["version_hash"]
    assert brief_body["html"].startswith("<!DOCTYPE html>")
    assert "双门禁" in brief_body["html"]
    assert Path(brief_body["artifacts"][0]["path"]).is_file()

    # 引用无状态输入的 job 一律 422（防张冠李戴）
    no_job_id = _solved_no_job(api, json_tables)
    mismatch = api.client.post(
        f"{HEADLESS_PREFIX}/assumptions/AS-1/executive-review",
        json={**scope, "plans": [{"no_job_id": no_job_id}]},
    )
    assert mismatch.status_code == 422, mismatch.text
    assert mismatch.json()["detail"]["error"] == "PLAN_SCOPE_MISMATCH"


# ---------------------------------------------------------------- 12 4.4 前端闭环支撑


def test_solve_no_non_success_branch_returns_409_not_500(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """4.4 卫生修复：``/no/solve`` 同步等到非成功终态必须 ``409``（job 行含 datetime 列，原先报 500）。"""
    payload = _solve_payload(
        json_tables,
        sync=True,
        include_paths=False,
        timeout_seconds=0.05,  # 极小超时 → 子进程被强杀并置 TIMED_OUT
    )
    response = api.client.post(f"{HEADLESS_PREFIX}/no/solve", json=payload)
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["error"].startswith("JOB_")
    assert body["job"]["status"] in {"TIMED_OUT", "FAILED", "CANCELLED"}
    # datetime 列必须已序列化为字符串（jsonable_encoder 生效）
    assert isinstance(body["job"]["created_at"], str)


def test_brief_download_serves_only_whitelisted_exported_files(
    api: _Api, json_tables: dict[str, list[dict[str, Any]]]
) -> None:
    """4.4 只读下载路由：白名单外 ``422``、不存在 ``404``、已导出简报可下载且零写库。"""
    bad = api.client.get(f"{HEADLESS_PREFIX}/briefs/download", params={"file": "../../project.sqlite"})
    assert bad.status_code == 422, bad.text
    assert bad.json()["detail"]["error"] == "BRIEF_FILE_INVALID"

    missing = api.client.get(
        f"{HEADLESS_PREFIX}/briefs/download", params={"file": "executive_brief_deadbeef.html"}
    )
    assert missing.status_code == 404, missing.text
    assert missing.json()["detail"]["error"] == "BRIEF_FILE_NOT_FOUND"

    gap_body, _no_job_id, _des_job_id = _executive_gap_from_jobs(api, json_tables)
    brief = api.client.post(
        f"{HEADLESS_PREFIX}/briefs/executive",
        json={"gap_report": gap_body, "plans": gap_body["plans"], "fmt": "xlsx"},
    )
    assert brief.status_code == 200, brief.text
    name = Path(brief.json()["artifacts"][0]["path"]).name

    download = api.client.get(f"{HEADLESS_PREFIX}/briefs/download", params={"file": name})
    assert download.status_code == 200, download.text
    assert download.content[:2] == b"PK"  # xlsx 为 ZIP 容器
    assert len(download.content) > 0

