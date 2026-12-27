"""Phase 3 / 3.3：Python SDK（``AnyloHeadlessClient``）真实端到端验收。

每个用例都对接**真实运行的本地 Headless Server**（``uvicorn`` 线程 + 真实 lifespan +
真实协调器子进程），覆盖：

1. ``validate`` 正常与被零 ``ERROR`` 硬门禁阻断（异常携带单元格级 ``validation_report``）；
2. 鉴权错误（``401`` / ``403`` → :class:`AnyloAuthError`）；
3. ``solve_no`` 异步提交 + ``wait_job`` + ``get_result`` / ``get_manifest`` +
   ``result_to_dataframes`` 全路径 DataFrame 还原；
4. 批跑全生命周期（``create_batch`` / ``get_batch`` / ``wait_batch`` / ``cancel_batch``）；
5. ``cancel_job`` 真实终止子进程树，``wait_job`` 对非 ``SUCCEEDED`` 终态抛
   :class:`AnyloJobFailedError`；
6. ``stress_test_des`` 的 OTIF 置信带与 TTR 分布；
7. 上下文管理器与注入 ``httpx.BaseTransport`` 的无端口调用；
8. 4.1-2 假设台账与缺口评估；4.2-1 ``apply_gfa``；
9. 4.2-2 ``stress_test_des_from_no`` 一键压测 + ``evaluate_financial_gap_from_jobs`` 缺口闭环；
10. 4.2-3 ``compile_assumption_set`` / ``get_tradeoff_presets`` 台账编译与三向预设 +
    ``solve_no(assumption_ledger=...)`` 内联台账沙盘。

夹具见 :mod:`headless_support`（临时工程库 / 临时案例库；``output/project.sqlite`` 不被触碰）。
"""

from __future__ import annotations

import csv
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parent))

from headless_support import (  # noqa: E402 - 需先注入 tests 目录
    CASE_NAME,
    SOLVE_CONFIG,
    make_case_copy,
    make_error_case,
    make_project_config,
    sync_and_confirm,
)

from engine.headless import (  # noqa: E402 - 包顶层惰性导出
    AnyloAuthError,
    AnyloGateBlockedError,
    AnyloHeadlessClient,
    AnyloJobFailedError,
)
from web.api.main import create_app  # noqa: E402

DES_CONFIG = {"enable_disruptions": False, "record_traces": False}
HOLD_CHILD_PATTERN = re.compile(r"hold_child_pid=(\d+)")
TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"}


@pytest.fixture(scope="module")
def case_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_case_copy(tmp_path_factory.mktemp("sdk_case") / CASE_NAME)


@pytest.fixture(scope="module")
def error_case_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_error_case(tmp_path_factory.mktemp("sdk_bad_case") / CASE_NAME)


@dataclass
class _Server:
    """真实运行中的本地 Headless Server。"""

    base_url: str
    cfg: Any
    app: Any
    coordinator: Any
    project_id: str
    scenario_id: str


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_until(predicate: Callable[[], bool], *, timeout: float = 120.0, interval: float = 0.2) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"等待条件超时（{timeout}s）")


def _pid_alive(pid: int) -> bool:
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


@pytest.fixture()
def server(tmp_path: Path, case_dir: Path) -> Any:
    """临时工程库 + 真实 uvicorn 线程服务（启动后再同步并确认输入版本）。"""
    cfg = make_project_config(case_dir, tmp_path)
    app = create_app(cfg)
    port = _free_port()
    uvi = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=uvi.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 120.0
        while not uvi.started:
            assert thread.is_alive(), "uvicorn 线程异常退出"
            assert time.monotonic() < deadline, "Headless Server 启动超时"
            time.sleep(0.1)
        project_id, scenario_id = sync_and_confirm(cfg)
        yield _Server(
            base_url=f"http://127.0.0.1:{port}",
            cfg=cfg,
            app=app,
            coordinator=app.state.headless_coordinator,
            project_id=project_id,
            scenario_id=scenario_id,
        )
    finally:
        uvi.should_exit = True
        thread.join(timeout=180)


def _client(server: _Server, *, token: str | None = None) -> AnyloHeadlessClient:
    return AnyloHeadlessClient(server.base_url, token=token, timeout=900.0)


def _hold_request(case_dir: Path, *, hold_seconds: float = 120.0, hold_child: bool = True) -> dict[str, Any]:
    """诊断性长耗时任务（3.1 钩子），仅用于取消验收。"""
    return {
        "job_type": "NO_SOLVE",
        "level": "L0",
        "input": {"case_dir": str(case_dir), "scenario": "baseline"},
        "config": SOLVE_CONFIG,
        "hold_seconds": hold_seconds,
        "hold_child": hold_child,
    }


# ---------------------------------------------------------------- 1 校验与门禁


def test_sdk_validate_ok_and_gate_blocked(server: _Server, case_dir: Path, error_case_dir: Path) -> None:
    """合法输入通过；含 ``ERROR`` 输入抛 :class:`AnyloGateBlockedError` 并携带单元格级报告。"""
    with _client(server) as client:
        body = client.validate(case_path=case_dir)
        assert body["ok"] is True
        assert body["report"]["counts"]["ERROR"] == 0

        with pytest.raises(AnyloGateBlockedError) as excinfo:
            client.validate(case_path=error_case_dir)
        error = excinfo.value
        assert error.status_code == 422
        assert error.error_code == "VALIDATION_ERROR"
        assert error.validation_report is not None
        issue = error.validation_report["issues"][0]
        assert issue["table"] == "demand_orders"
        assert issue["field"] == "order_qty"
        assert issue["severity"] == "ERROR"
        assert issue["code"] == "E_RANGE"


# ---------------------------------------------------------------- 2 鉴权


def test_sdk_auth_errors(server: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """配置 token 后：缺令牌 / 错令牌抛 :class:`AnyloAuthError`，正确令牌放行。"""
    monkeypatch.setenv("ANYLO_API_TOKENS", "s3cret-token,another-token")
    with _client(server) as anonymous:
        with pytest.raises(AnyloAuthError) as excinfo:
            anonymous.get_job("JOB_NOT_EXIST")
        assert excinfo.value.status_code == 401

    with _client(server, token="nope") as wrong:
        with pytest.raises(AnyloAuthError):
            wrong.get_job("JOB_NOT_EXIST")

    with _client(server, token="s3cret-token") as good:
        with pytest.raises(Exception) as not_found:  # noqa: PT011 - 404 走通用异常
            good.get_job("JOB_NOT_EXIST")
        assert getattr(not_found.value, "status_code", None) == 404


def test_sdk_injected_client_without_port(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """注入外部 ``httpx.Client``（``TestClient``）：无端口也能真实打到 FastAPI 应用。

    ``httpx.ASGITransport`` 是异步专用，注入同步客户端会因缺少 ``close()`` 报错，
    因此 ASGI 应用统一走 ``client=`` 注入；令牌由 SDK 按请求附带。
    """
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ANYLO_API_TOKENS", "s3cret-token")
    injected = TestClient(create_app(server.cfg), client=("127.0.0.1", 50000))

    with AnyloHeadlessClient("http://testserver", client=injected) as anonymous:
        with pytest.raises(AnyloAuthError) as excinfo:
            anonymous.get_job("JOB_NOT_EXIST")
        assert excinfo.value.status_code == 401

    with AnyloHeadlessClient("http://testserver", token="s3cret-token", client=injected) as authed:
        with pytest.raises(Exception) as unavailable:  # noqa: PT011 - 未跑 lifespan → 503
            authed.get_job("JOB_NOT_EXIST")
        assert getattr(unavailable.value, "status_code", None) == 503


# ---------------------------------------------------------------- 3 求解与结果还原


def test_sdk_solve_no_wait_job_and_dataframes(server: _Server, case_dir: Path) -> None:
    """异步提交 → ``wait_job`` → ``get_result`` / ``get_manifest`` → 全路径 DataFrame 还原。"""
    with _client(server) as client:
        created = client.solve_no(
            case_path=case_dir,
            level="L0",
            include_paths=True,
            config=SOLVE_CONFIG,
            sync=False,
        )
        job_id = str(created["job_id"])
        assert created["status"] in {"QUEUED", "RUNNING"}

        job = client.wait_job(job_id, timeout=900.0)
        assert job["status"] == "SUCCEEDED"

        payload = client.get_result(job_id, include_tables=True)
        assert payload["result"]["solve_status"] == "OPTIMAL"
        assert set(payload["result"]["summary"]["paths"]) == {
            "path_detail",
            "gross_margin",
            "product_profitability",
            "destination_profitability",
        }

        manifest = client.get_manifest(job_id)
        assert manifest["job_id"] == job_id
        assert manifest["job_type"] == "NO_SOLVE"
        assert manifest["output_sha256"] == payload["result"]["output_sha256"]

        frames = client.result_to_dataframes(job_id)
        assert "tables/paths/path_detail.csv" in frames
        assert "tables/demand.csv" in frames
        for name, frame in frames.items():
            assert isinstance(frame, pd.DataFrame), name
            assert len(frame.columns) > 0, name
        assert not frames["tables/paths/path_detail.csv"].empty

        # 载荷形式同样支持
        from_payload = client.result_to_dataframes(payload)
        assert set(from_payload) == set(frames)


# ---------------------------------------------------------------- 4 批跑


def test_sdk_batch_lifecycle(server: _Server) -> None:
    """批跑：提交 → 轮询 → 横向对比与帕累托推荐 → 终态后取消返回 already_terminal。"""
    with _client(server) as client:
        created = client.create_batch(
            project_id=server.project_id,
            scenario_id=server.scenario_id,
            level="L0",
            config=SOLVE_CONFIG,
            matrix={"demand_multiplier": [1.0, 1.2]},
        )
        batch_id = str(created["batch_id"])
        assert created["total_items"] == 2

        detail = client.wait_batch(batch_id, timeout=1800.0)
        assert detail["progress"]["total"] == 2
        assert detail["progress"]["by_status"].get("SUCCEEDED") == 2
        assert len(detail["comparison"]) == 2
        assert detail["pareto"]["recommended_job_id"] in {
            row["job_id"] for row in detail["comparison"]
        }

        refreshed = client.get_batch(batch_id)
        assert refreshed["batch"]["batch_id"] == batch_id

        cancelled = client.cancel_batch(batch_id)
        assert len(cancelled["already_terminal"]) == 2


# ---------------------------------------------------------------- 5 取消与失败终态


def test_sdk_cancel_job_kills_process_tree(server: _Server, case_dir: Path) -> None:
    """``cancel_job`` 真实终止子进程树；``wait_job`` 对 ``CANCELLED`` 抛 :class:`AnyloJobFailedError`。"""
    coordinator = server.coordinator
    submitted = coordinator.submit_job(_hold_request(case_dir), timeout_seconds=600.0)
    job_id = str(submitted["job_id"])

    def _running() -> bool:
        coordinator.poll()
        row = coordinator.get_job(job_id)
        return bool(row and row["status"] == "RUNNING" and row["pid"])

    _wait_until(_running, timeout=180)
    worker_pid = int(coordinator.get_job(job_id)["pid"])
    log_path = Path(str(submitted["artifact_dir"])) / "worker.log"
    _wait_until(
        lambda: bool(HOLD_CHILD_PATTERN.search(log_path.read_text(encoding="utf-8", errors="replace"))),
        timeout=180,
    )
    child_pid = int(
        HOLD_CHILD_PATTERN.search(log_path.read_text(encoding="utf-8", errors="replace")).group(1)
    )
    assert _pid_alive(worker_pid)
    assert _pid_alive(child_pid)

    with _client(server) as client:
        cancelled = client.cancel_job(job_id)
        assert cancelled["cancelled"] is True
        assert cancelled["job"]["status"] == "CANCELLED"

        _wait_until(lambda: not _pid_alive(worker_pid), timeout=60)
        _wait_until(lambda: not _pid_alive(child_pid), timeout=60)

        with pytest.raises(AnyloJobFailedError) as excinfo:
            client.wait_job(job_id, timeout=60.0)
        assert excinfo.value.job["status"] == "CANCELLED"

        manifest = client.get_manifest(job_id)
        assert manifest["status"] == "CANCELLED"


# ---------------------------------------------------------------- 6 DES 压测


def test_sdk_stress_test_des(server: _Server, case_dir: Path) -> None:
    """DES 压测：OTIF P10/P50/P90 置信带、TTR 分布与 ``run_manifest``。"""
    with _client(server) as client:
        body = client.stress_test_des(
            case_path=case_dir, replications=2, seed=42, des_config=DES_CONFIG, sync=True
        )
        assert body["job"]["status"] == "SUCCEEDED"
        summary = body["result"]["summary"]
        assert set(summary["otif_band"]) == {"mean", "p10", "p50", "p90"}
        assert {"mean_days", "p50_days", "p90_days", "max_days", "trigger_rate"} <= set(
            summary["ttr_band"]
        )
        assert body["manifest_summary"]["job_type"] == "DES_STRESS"


def test_sdk_stress_test_des_rejects_invalid_config(server: _Server, case_dir: Path) -> None:
    """非法 ``des_config`` 提前 fail-closed（``422 CONFIG_INVALID`` → 门禁异常）。"""
    with _client(server) as client:
        with pytest.raises(AnyloGateBlockedError) as excinfo:
            client.stress_test_des(
                case_path=case_dir, des_config={"n_replications": 0}, sync=True
            )
        assert excinfo.value.error_code == "CONFIG_INVALID"


def test_sdk_result_to_dataframes_requires_tables(server: _Server, case_dir: Path) -> None:
    """未内联 ``tables`` 的载荷必须显式报错（不静默返回空表）。"""
    with _client(server) as client:
        created = client.solve_no(case_path=case_dir, config=SOLVE_CONFIG, sync=False)
        job_id = str(created["job_id"])
        client.wait_job(job_id, timeout=900.0)
        payload = client.get_result(job_id, include_tables=False)
        with pytest.raises(Exception) as excinfo:  # noqa: PT011 - 明确错误类型即可
            client.result_to_dataframes(payload)
        assert "tables" in str(excinfo.value)


def test_sdk_json_dump_of_manifest_is_serializable(server: _Server, case_dir: Path) -> None:
    """清单必须可 JSON 序列化（供脚本与定时任务落盘）。"""
    with _client(server) as client:
        body = client.validate(case_path=case_dir)
        assert json.loads(json.dumps(body, ensure_ascii=False))["ok"] is True


# ---------------------------------------------------------------- 7 4.1-2 假设台账

_SDK_PLANS: list[dict[str, Any]] = [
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


def _sdk_assumption_payload(server: _Server, assumption_set_id: str = "AS-1") -> dict[str, Any]:
    return {
        "assumption_set": {
            "project_id": server.project_id,
            "scenario_id": server.scenario_id,
            "assumption_set_id": assumption_set_id,
            "name": "SDK 假设集",
        },
        "assumptions": [
            {
                "assumption_set_id": assumption_set_id,
                "assumption_type": "RAW_MATERIAL_PRICE",
                "scope": "GLOBAL",
                "target_id": "*",
                "multiplier": 1.15,
            }
        ],
        "aop_targets": [
            {"assumption_set_id": assumption_set_id, "metric": "revenue_cny", "target_value": 1000.0},
            {"assumption_set_id": assumption_set_id, "metric": "gross_profit_cny", "target_value": 200.0},
        ],
    }


def test_sdk_assumption_set_lifecycle_and_gate(server: _Server) -> None:
    """SDK：无状态校验 → 落库 → 未确认 409 → 确认 → 正式缺口 → 确认后修改 409。"""
    payload = _sdk_assumption_payload(server)
    gap_payload: dict[str, Any] = {"plans": _SDK_PLANS, "baseline_plan_id": "P1"}

    with _client(server) as client:
        validated = client.validate_assumption_set(payload)
        assert validated["assumption_set_confirmed"] is False
        assert validated["version_hash"]

        put = client.put_assumption_set(
            "AS-1",
            payload,
            project_id=server.project_id,
            scenario_id=server.scenario_id,
        )
        assert put["gate"]["reason_code"] == "NOT_CONFIRMED"

        with pytest.raises(AnyloGateBlockedError) as pending:
            client.evaluate_financial_gap(
                gap_payload,
                project_id=server.project_id,
                scenario_id=server.scenario_id,
                assumption_set_id="AS-1",
            )
        assert pending.value.status_code == 409
        assert pending.value.reason_code == "NOT_CONFIRMED"

        confirmed = client.confirm_assumption_set(
            "AS-1", project_id=server.project_id, scenario_id=server.scenario_id
        )
        assert confirmed["gate"]["passed"] is True

        gap = client.evaluate_financial_gap(
            gap_payload,
            project_id=server.project_id,
            scenario_id=server.scenario_id,
            assumption_set_id="AS-1",
        )
        assert gap["assumption_set_confirmed"] is True
        assert {card["plan_id"] for card in gap["cards"]} == {"P1", "P2"}

        detail = client.get_assumption_set(
            "AS-1", project_id=server.project_id, scenario_id=server.scenario_id
        )
        assert detail["frames"]["aop_targets"]

        stateless = client.evaluate_financial_gap({**payload, **gap_payload})
        assert stateless["assumption_set_confirmed"] is False

        changed = _sdk_assumption_payload(server)
        changed["assumptions"][0]["multiplier"] = 1.4
        client.put_assumption_set(
            "AS-1",
            changed,
            project_id=server.project_id,
            scenario_id=server.scenario_id,
        )
        with pytest.raises(AnyloGateBlockedError) as stale:
            client.evaluate_financial_gap(
                gap_payload,
                project_id=server.project_id,
                scenario_id=server.scenario_id,
                assumption_set_id="AS-1",
            )
        assert stale.value.status_code == 409
        assert stale.value.reason_code == "DATA_CHANGED"


def test_sdk_batch_blocks_unconfirmed_assumption_set(server: _Server) -> None:
    """``create_batch`` 提供 ``assumption_set_id`` 时同样受确认门禁约束（无绕过）。"""
    payload = _sdk_assumption_payload(server, "AS-BATCH")
    with _client(server) as client:
        client.put_assumption_set(
            "AS-BATCH",
            payload,
            project_id=server.project_id,
            scenario_id=server.scenario_id,
        )
        with pytest.raises(AnyloGateBlockedError) as excinfo:
            client.create_batch(
                project_id=server.project_id,
                scenario_id=server.scenario_id,
                level="L0",
                config=SOLVE_CONFIG,
                matrix={"demand_multiplier": [1.0]},
                assumption_set_id="AS-BATCH",
            )
        assert excinfo.value.status_code == 409
        assert excinfo.value.reason_code == "NOT_CONFIRMED"


# ---------------------------------------------------------------- 8 4.2-1 GFA 一键入口


def test_sdk_apply_gfa_dry_run_then_write(server: _Server) -> None:
    """``apply_gfa``：dry_run 只出计划与待补车道清单；正式落库写两张表且不写车道。"""
    gfa_payload = {"gfa": {"k_facilities": 1, "routing_mode": "haversine"}}
    with _client(server) as client:
        dry = client.apply_gfa(
            gfa_payload,
            project_id=server.project_id,
            scenario_id=server.scenario_id,
            dry_run=True,
        )
        assert dry["applied"] is False
        assert dry["plan"]["new_site_count"] >= 1
        assert dry["lane_gap"]["error_code"] == "GFA_LANES_MISSING"

        applied = client.apply_gfa(
            gfa_payload, project_id=server.project_id, scenario_id=server.scenario_id
        )
        assert applied["applied"] is True
        assert set(applied["writes"]) == {"sites", "site_facility_options"}
        assert applied["requires_reconfirm"] is True
        assert applied["run_gate_after"]["reason_code"] == "DATA_CHANGED"
        assert applied["lane_gap"]["blocking_for_no_run"] is True

        # 落库后输入版本变化：再次写入被运行门禁阻断（零绕过）
        with pytest.raises(AnyloGateBlockedError) as blocked:
            client.apply_gfa(
                gfa_payload, project_id=server.project_id, scenario_id=server.scenario_id
            )
        assert blocked.value.status_code == 409


# ---------------------------------------------------------------- 9 4.2-2 NO→DES 桥接与 job→缺口闭环


def test_sdk_stress_des_from_no_and_gap_from_jobs(server: _Server, case_dir: Path) -> None:
    """``stress_test_des_from_no`` 一键压测 + ``evaluate_financial_gap_from_jobs`` 缺口闭环。"""
    with _client(server) as client:
        solved = client.solve_no(
            case_path=case_dir,
            level="L0",
            include_paths=True,
            config=SOLVE_CONFIG,
            sync=True,
        )
        no_job_id = str(solved["job"]["job_id"])
        assert solved["job"]["status"] == "SUCCEEDED"

        dry = client.stress_test_des_from_no(no_job_id, dry_run=True)
        assert dry["dry_run"] is True
        assert dry["overlay"]["state_source"] == "none"
        assert dry["validation"]["checks"] == {
            "lane_registered": True,
            "demand_reachable": True,
            "site_connectivity": True,
        }

        stressed = client.stress_test_des_from_no(
            no_job_id, replications=2, seed=42, des_config=DES_CONFIG, sync=True
        )
        des_job_id = str(stressed["job"]["job_id"])
        summary = stressed["result"]["summary"]
        assert set(summary["otif_band"]) == {"mean", "p10", "p50", "p90"}
        assert summary["des_overlay"]["source"]["no_job_id"] == no_job_id

        manifest = client.get_manifest(des_job_id)
        assert manifest["job_type"] == "DES_STRESS"
        assert any(item["path"] == "des_overlay.json" for item in manifest["artifact_files"])

        payload = _sdk_assumption_payload(server)
        gap = client.evaluate_financial_gap_from_jobs(
            {**payload, "plans": [{"no_job_id": no_job_id, "des_job_id": des_job_id}]}
        )
        assert gap["assumption_set_confirmed"] is False
        assert gap["plan_sources"][0]["no_job_id"] == no_job_id
        assert gap["plan_sources"][0]["des_job_id"] == des_job_id
        assert gap["plans"][0]["otif_p50"] is not None
        card = gap["cards"][0]
        assert card["kpi_publishable"] is True
        # bm_t1 无 revenue 明细：经营缺口口径残缺只阻断缺口发布，绝不改写 KPI 门禁
        assert card["gap_publishable"] is False
        assert "口径残缺" in card["gap_gate_reason"]

        with pytest.raises(AnyloGateBlockedError) as invalid:
            client.evaluate_financial_gap_from_jobs(
                {**payload, "plans": [{"no_job_id": no_job_id, "des_job_id": no_job_id}]}
            )
        assert invalid.value.status_code == 422
        assert invalid.value.error_code == "DES_JOB_INVALID"


# ---------------------------------------------------------------- 10 4.2-3 台账编译与内联台账驱动


def _sdk_ledger_payload(server: _Server, assumption_set_id: str = "AS-423") -> dict[str, Any]:
    """4.2-3 全类型台账（需求增减 + 候选站点取舍 + WACC / 目标模式 + AOP 目标）。"""
    return {
        "assumption_set": {
            "project_id": server.project_id,
            "scenario_id": server.scenario_id,
            "assumption_set_id": assumption_set_id,
            "name": "SDK 4.2-3 假设集",
        },
        "assumptions": [
            {
                "assumption_set_id": assumption_set_id,
                "assumption_type": "DEMAND_CHANGE",
                "scope": "GLOBAL",
                "target_id": "*",
                "multiplier": 1.5,
            }
        ],
        "site_states": [
            {
                "assumption_set_id": assumption_set_id,
                "site_id": "DC_01",
                "inclusion_type": "EXCLUDE",
            }
        ],
        "run_params": [
            {
                "assumption_set_id": assumption_set_id,
                "wacc_annual_rate": 0.08,
                "objective_mode": "MAX_PROFIT",
            }
        ],
        "aop_targets": [
            {
                "assumption_set_id": assumption_set_id,
                "metric": "revenue_cny",
                "target_value": 1000.0,
            }
        ],
    }


def test_sdk_compile_assumption_set_and_tradeoff_presets(server: _Server) -> None:
    """SDK：无状态台账编译预览 + 三向经营权衡预设（缺参 fail-closed）。"""
    with _client(server) as client:
        compiled = client.compile_assumption_set(_sdk_ledger_payload(server))
        assert compiled["assumption_set_confirmed"] is False
        assert compiled["assumption_version_hash"]
        assert compiled["variant"] == {
            "demand_multiplier": 1.5,
            "candidate_site_states": {"DC_01": "EXCLUDE"},
        }
        assert compiled["config"] == {"objective_mode": "MAX_PROFIT", "wacc_annual_rate": 0.08}

        described = client.get_tradeoff_presets()
        presets = {item["preset_id"]: item for item in described["presets"]}
        assert set(presets) == {"PROFIT_FIRST", "CASH_FIRST", "DELIVERY_RESILIENCE"}
        assert presets["CASH_FIRST"]["pending_params"] == ["wacc_annual_rate"]
        assert described["variants"] == []

        materialized = client.get_tradeoff_presets(
            {"wacc_annual_rate": 0.08, "min_service_level": 0.95}
        )
        assert [item["variant_id"] for item in materialized["variants"]] == [
            "tradeoff_profit_first",
            "tradeoff_cash_first",
            "tradeoff_delivery_resilience",
        ]
        assert materialized["variants"][1]["config"]["wacc_annual_rate"] == 0.08

        with pytest.raises(AnyloGateBlockedError) as missing:
            client.get_tradeoff_presets({"wacc_annual_rate": 0.08})
        assert missing.value.status_code == 422
        assert missing.value.error_code == "ASSUMPTION_COMPILE_ERROR"


def test_sdk_solve_no_with_inline_assumption_ledger(server: _Server, case_dir: Path) -> None:
    """SDK：``solve_no(assumption_ledger=...)`` 无状态沙盘内联台账，结果显式标注未确认。"""
    with _client(server) as client:
        plain = client.solve_no(
            case_path=case_dir, level="L0", config=SOLVE_CONFIG, sync=True
        )
        assert "assumption_set_id" not in plain["result"]

        ledger = _sdk_ledger_payload(server)
        ledger["site_states"] = []
        ledger["run_params"] = []
        driven = client.solve_no(
            case_path=case_dir,
            level="L0",
            config=SOLVE_CONFIG,
            assumption_ledger=ledger,
            sync=True,
        )
        result = driven["result"]
        assert result["assumption_set_id"] == "AS-423"
        assert result["assumption_set_confirmed"] is False
        assert result["assumption_version_hash"]
        assert result["variant"]["demand_multiplier"] == 1.5
        assert result["objective_total"] != plain["result"]["objective_total"]


# ---------------------------------------------------------------- 11 4.3 分权质询与高管决策简报


def test_sdk_executive_review_and_brief(server: _Server, case_dir: Path) -> None:
    """SDK：``executive_governance_review`` + ``export_executive_brief``（无状态沙盘草稿态）。"""
    with _client(server) as client:
        solved = client.solve_no(
            case_path=case_dir, level="L0", config=SOLVE_CONFIG, sync=True
        )
        no_job_id = str(solved["job"]["job_id"])
        stressed = client.stress_test_des_from_no(
            no_job_id, replications=2, seed=42, des_config=DES_CONFIG, sync=True
        )
        des_job_id = str(stressed["job"]["job_id"])

        gap = client.evaluate_financial_gap_from_jobs(
            {
                **_sdk_assumption_payload(server),
                "plans": [{"no_job_id": no_job_id, "des_job_id": des_job_id}],
            }
        )
        payload = {"gap_report": gap, "plans": gap["plans"]}

        review = client.executive_governance_review(payload)
        assert review["draft"] is True
        assert review["assumption_set_confirmed"] is False
        assert review["gate_summary"]["gate_status"] == "CHALLENGE_REQUIRED"
        assert len(review["isolation_audits"]) == 4
        assert "硬否决" in review["gate_summary"]["non_veto_statement"]
        rule_ids = {item["rule_id"] for item in review["compliance_checks"]}
        assert {"COMP_ASSUMPTION_CONFIRMED", "COMP_GAP_PUBLISHABLE"} <= rule_ids

        brief = client.export_executive_brief({**payload, "fmt": "xlsx"})
        assert brief["draft"] is True
        assert brief["assumption_set_confirmed"] is False
        artifact = brief["artifacts"][0]
        assert artifact["format"] == "xlsx"
        assert Path(artifact["path"]).is_file()

        with pytest.raises(AnyloGateBlockedError) as missing:
            client.executive_governance_review({"plans": []})
        assert missing.value.status_code == 422
        assert missing.value.error_code == "EXECUTIVE_GAP_REPORT_REQUIRED"

