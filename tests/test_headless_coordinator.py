"""Phase 3 / 3.1：子进程隔离协调器的**真实执行**验收（全部用例都会拉起真实子进程）。

覆盖 3.1 必测场景：

1. 真实子进程求解 → ``run_manifest.json`` 强制字段齐全、产物摘要自洽；
2. 幂等键重复提交 → 返回同一 ``job_id``、不重复求解；
3. 运行中 ``cancel_job`` → 状态 ``CANCELLED``、**进程树**（含派生辅助进程）确实退出、
   后续排队任务不被阻塞；排队中取消则不派发；
4. 短超时 → 自动强杀 + ``TIMED_OUT`` + 协调器补写清单；
5. ``max_concurrency=2`` 提交 4 个任务 → 并发上限与排队行为；
6. 服务重启恢复 → 残留 ``RUNNING`` / ``QUEUED`` 显式标 ``FAILED``（``PROCESS_INTERRUPTED``）；
7. 同一真实 NO 任务跑两次 → ``input_sha256`` / ``output_sha256`` / 目标值逐位一致，
   并用 :func:`engine.headless.manifest.verify_deterministic_rerun` 做独立复跑核验；
8. 批次（``headless_batches`` / ``headless_batch_items``）状态汇总。

夹具说明：真实案例 ``cases/benchmarks/bm_t1_single_chain`` 的 ``base/`` 缺
``production_shift_tiers.csv``（NO-L1 必需输入），因此在**临时副本**中补一份 DEFAULT
阶梯行以覆盖 L1/L2/L3；``cases/`` 只读目录本身不被改动。
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from engine.headless.coordinator import HeadlessJobCoordinator
from engine.headless.manifest import (
    MANIFEST_FILENAME,
    REQUEST_FILENAME,
    WORKER_LOG_FILENAME,
    missing_manifest_fields,
    read_manifest,
    verify_artifact_digests,
    verify_deterministic_rerun,
)

ROOT = Path(__file__).resolve().parents[1]
CASE_SOURCE = ROOT / "cases" / "benchmarks" / "bm_t1_single_chain"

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
    target = tmp_path_factory.mktemp("headless_case") / "bm_t1_single_chain"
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


def _no_request(case_dir: Path, *, level: str = "L0", **extra: Any) -> dict[str, Any]:
    request: dict[str, Any] = {
        "job_type": "NO_SOLVE",
        "level": level,
        "input": {"case_dir": str(case_dir), "scenario": "baseline"},
        "config": {"period_days": 30, "num_periods": 6, "time_limit_seconds": 30.0},
        "max_threads": 2,
    }
    request.update(extra)
    return request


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


def _wait_until(predicate: Callable[[], bool], *, timeout: float = 60.0, interval: float = 0.1) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"等待条件超时（{timeout}s）")


def _wait_pid_gone(pid: int, *, timeout: float = 20.0) -> None:
    _wait_until(lambda: not _pid_alive(pid), timeout=timeout)


def _kill_pid_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(  # noqa: S603
            ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False
        )
    else:  # pragma: no cover - 本仓库验收在 Windows 上执行
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass


@pytest.fixture()
def coordinator_factory(tmp_path: Path):
    """按需创建协调器（独立状态库 + runs 目录），测试结束统一收尾。"""
    created: list[HeadlessJobCoordinator] = []

    def _make(
        *, max_concurrency: int = 2, recover_on_start: bool = True, name: str = "state"
    ) -> HeadlessJobCoordinator:
        coordinator = HeadlessJobCoordinator(
            db_url_or_path=tmp_path / f"{name}.sqlite",
            runs_dir=tmp_path / f"runs-{name}",
            max_concurrency=max_concurrency,
            poll_interval_seconds=0.05,
            recover_on_start=recover_on_start,
        )
        created.append(coordinator)
        return coordinator

    yield _make

    for coordinator in created:
        try:
            coordinator.stop(cancel_running=True)
        except Exception:  # noqa: BLE001 - 收尾失败不应掩盖断言失败
            pass


# ---------------------------------------------------------------- 1. 真实求解 + 清单


def test_real_subprocess_solve_writes_manifest_and_artifacts(
    case_dir: Path, coordinator_factory
) -> None:
    coordinator = coordinator_factory()
    job = coordinator.submit_job(_no_request(case_dir, level="L0"))
    final = coordinator.wait_for(str(job["job_id"]), timeout_seconds=300)

    assert final["status"] == "SUCCEEDED"
    assert final["pid"] is None
    assert final["finished_at"] is not None

    job_dir = Path(final["artifact_dir"])
    manifest = read_manifest(job_dir / MANIFEST_FILENAME)
    assert missing_manifest_fields(manifest) == []
    assert manifest["status"] == "SUCCEEDED"
    assert manifest["solve_status"] in ("OPTIMAL", "FEASIBLE")
    assert manifest["job_id"] == job["job_id"]
    assert manifest["job_type"] == "NO_SOLVE"
    assert manifest["level"] == "L0"
    assert manifest["input_sha256"] and manifest["config_sha256"] and manifest["output_sha256"]
    assert manifest["solver_name"] and manifest["solver_version"]
    assert manifest["max_threads"] == 2
    assert manifest["timeout_seconds"] == pytest.approx(1800.0)
    assert manifest["git_commit"] != "unknown"
    assert manifest["elapsed_seconds"] >= 0.0

    paths = {item["path"] for item in manifest["artifact_files"]}
    assert REQUEST_FILENAME in paths
    assert "result.json" in paths
    assert any(path.startswith("tables/") for path in paths)
    assert verify_artifact_digests(job_dir, manifest) == []
    assert (job_dir / WORKER_LOG_FILENAME).is_file()


# ---------------------------------------------------------------- 2. 幂等


def test_idempotency_key_returns_same_job_without_solving_twice(
    case_dir: Path, coordinator_factory
) -> None:
    coordinator = coordinator_factory()
    first = coordinator.submit_job(_no_request(case_dir), idempotency_key="idem-1")
    second = coordinator.submit_job(_no_request(case_dir), idempotency_key="idem-1")

    assert first["created"] is True
    assert second["created"] is False
    assert second["job_id"] == first["job_id"]
    assert len(coordinator.list_jobs()) == 1
    assert len(list(coordinator.jobs_dir.iterdir())) == 1

    final = coordinator.wait_for(str(first["job_id"]), timeout_seconds=300)
    assert final["status"] == "SUCCEEDED"


# ---------------------------------------------------------------- 3. 取消


def test_cancel_running_job_kills_process_tree_and_unblocks_queue(
    case_dir: Path, coordinator_factory
) -> None:
    coordinator = coordinator_factory(max_concurrency=1)
    held = coordinator.submit_job(
        _no_request(case_dir, hold_seconds=120, hold_child=True),
        timeout_seconds=600.0,
    )
    held_id = str(held["job_id"])
    queued = coordinator.submit_job(_no_request(case_dir, level="L0"), timeout_seconds=600.0)
    queued_id = str(queued["job_id"])

    def _held_running() -> bool:
        coordinator.poll()
        row = coordinator.get_job(held_id)
        return bool(row and row["status"] == "RUNNING" and row["pid"])

    _wait_until(_held_running, timeout=60)
    worker_pid = int(coordinator.get_job(held_id)["pid"])
    log_path = Path(held["artifact_dir"]) / WORKER_LOG_FILENAME
    _wait_until(
        lambda: bool(HOLD_CHILD_PATTERN.search(log_path.read_text(encoding="utf-8", errors="replace"))),
        timeout=60,
    )
    child_pid = int(HOLD_CHILD_PATTERN.search(log_path.read_text(encoding="utf-8")).group(1))
    assert _pid_alive(worker_pid)
    assert _pid_alive(child_pid)

    # 并发上限为 1：后续任务必须处于排队态
    assert coordinator.get_job(queued_id)["status"] == "QUEUED"

    cancelled = coordinator.cancel_job(held_id)
    assert cancelled["cancelled"] is True
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["error_code"] == "CANCELLED"
    assert cancelled["exit_code"] is not None
    assert cancelled["pid"] is None

    _wait_pid_gone(worker_pid)
    _wait_pid_gone(child_pid)

    manifest = read_manifest(Path(held["artifact_dir"]) / MANIFEST_FILENAME)
    assert missing_manifest_fields(manifest) == []
    assert manifest["status"] == "CANCELLED"
    assert manifest["error_code"] == "CANCELLED"

    # 取消后排队任务必须被派发并成功
    final = coordinator.wait_for(queued_id, timeout_seconds=300)
    assert final["status"] == "SUCCEEDED"


def test_cancel_queued_job_is_not_dispatched(case_dir: Path, coordinator_factory) -> None:
    coordinator = coordinator_factory(max_concurrency=1)
    holder = coordinator.submit_job(
        _no_request(case_dir, hold_seconds=120), timeout_seconds=600.0
    )
    holder_id = str(holder["job_id"])
    _wait_until(
        lambda: (coordinator.poll() or True)
        and (coordinator.get_job(holder_id) or {}).get("status") == "RUNNING",
        timeout=60,
    )

    waiting = coordinator.submit_job(_no_request(case_dir), timeout_seconds=600.0)
    waiting_id = str(waiting["job_id"])
    assert coordinator.get_job(waiting_id)["status"] == "QUEUED"

    cancelled = coordinator.cancel_job(waiting_id)
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["error_code"] == "CANCELLED_BEFORE_DISPATCH"
    assert cancelled["pid"] is None

    job_dir = Path(waiting["artifact_dir"])
    manifest = read_manifest(job_dir / MANIFEST_FILENAME)
    assert manifest["status"] == "CANCELLED"
    assert not (job_dir / WORKER_LOG_FILENAME).exists()

    coordinator.cancel_job(holder_id)


# ---------------------------------------------------------------- 4. 超时


def test_timeout_kills_job_and_writes_manifest(case_dir: Path, coordinator_factory) -> None:
    coordinator = coordinator_factory()
    job = coordinator.submit_job(
        _no_request(case_dir, hold_seconds=120), timeout_seconds=1.5
    )
    job_id = str(job["job_id"])
    final = coordinator.wait_for(job_id, timeout_seconds=120)

    assert final["status"] == "TIMED_OUT"
    assert final["error_code"] == "TIMEOUT"
    assert final["pid"] is None
    assert coordinator.running_job_ids() == []

    job_dir = Path(final["artifact_dir"])
    manifest = read_manifest(job_dir / MANIFEST_FILENAME)
    assert missing_manifest_fields(manifest) == []
    assert manifest["status"] == "TIMED_OUT"
    assert manifest["error_code"] == "TIMEOUT"
    assert manifest["kpi_publishable"] is False
    assert {item["path"] for item in manifest["artifact_files"]} == {REQUEST_FILENAME}

    # 子进程确实被强杀（清单里记录了退出码）
    assert manifest["exit_code"] is not None


# ---------------------------------------------------------------- 5. 并发上限


def test_max_concurrency_two_with_four_jobs(case_dir: Path, coordinator_factory) -> None:
    coordinator = coordinator_factory(max_concurrency=2)
    jobs = [
        coordinator.submit_job(
            _no_request(case_dir, hold_seconds=1.0), timeout_seconds=600.0
        )
        for _ in range(4)
    ]
    job_ids = [str(job["job_id"]) for job in jobs]

    max_running = 0
    max_queued = 0
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        coordinator.poll()
        rows = coordinator.list_jobs()
        statuses = [str(row["status"]) for row in rows]
        max_running = max(max_running, statuses.count("RUNNING"))
        max_queued = max(max_queued, statuses.count("QUEUED"))
        if all(status in ("SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT") for status in statuses):
            break
        time.sleep(0.05)

    assert max_running == 2, f"并发上限应被遵守，实际最大并发 {max_running}"
    assert max_queued >= 1, "4 个任务在并发上限 2 下应出现排队"
    finals = [coordinator.get_job(job_id) for job_id in job_ids]
    assert all(row and row["status"] == "SUCCEEDED" for row in finals)


# ---------------------------------------------------------------- 6. 重启恢复


def test_restart_recovery_marks_stale_jobs_failed(case_dir: Path, coordinator_factory) -> None:
    first = coordinator_factory(recover_on_start=False, name="state-a")
    job = first.submit_job(_no_request(case_dir, hold_seconds=120), timeout_seconds=600.0)
    job_id = str(job["job_id"])
    _wait_until(
        lambda: (first.poll() or True)
        and (first.get_job(job_id) or {}).get("status") == "RUNNING",
        timeout=60,
    )
    orphan_pid = int(first.get_job(job_id)["pid"])

    # 模拟服务重启：新协调器接管同一状态库
    second = coordinator_factory(recover_on_start=True, name="state-a")
    assert second.recovered_stale_jobs == 1
    row = second.get_job(job_id)
    assert row["status"] == "FAILED"
    assert row["error_code"] == "PROCESS_INTERRUPTED"
    assert row["pid"] is None
    assert row["finished_at"] is not None

    # 新协调器不得重新派发已判失败的脏任务
    second.poll()
    assert second.running_job_ids() == []
    assert second.get_job(job_id)["status"] == "FAILED"

    # 收尾：孤儿进程由测试负责清理（重启场景下旧协调器已不可用）
    _kill_pid_tree(orphan_pid)
    _wait_pid_gone(orphan_pid)


# ---------------------------------------------------------------- 7. 可复现性


def test_deterministic_rerun_matches_fingerprints(
    case_dir: Path, coordinator_factory, tmp_path: Path
) -> None:
    coordinator = coordinator_factory()
    first = coordinator.submit_job(_no_request(case_dir, level="L0"))
    second = coordinator.submit_job(_no_request(case_dir, level="L0"))
    first_final = coordinator.wait_for(str(first["job_id"]), timeout_seconds=300)
    second_final = coordinator.wait_for(str(second["job_id"]), timeout_seconds=300)

    assert first_final["status"] == "SUCCEEDED"
    assert second_final["status"] == "SUCCEEDED"

    manifest_a = read_manifest(Path(first_final["manifest_path"]))
    manifest_b = read_manifest(Path(second_final["manifest_path"]))
    assert missing_manifest_fields(manifest_a) == []
    assert missing_manifest_fields(manifest_b) == []
    assert manifest_a["input_sha256"] == manifest_b["input_sha256"]
    assert manifest_a["config_sha256"] == manifest_b["config_sha256"]
    assert manifest_a["output_sha256"] == manifest_b["output_sha256"]
    assert manifest_a["objective_total"] == manifest_b["objective_total"]
    assert manifest_a["solve_status"] == manifest_b["solve_status"]

    comparison = verify_deterministic_rerun(
        Path(first_final["manifest_path"]), work_dir=tmp_path / "rerun"
    )
    assert comparison["identical"] is True
    assert comparison["input_sha256_identical"] is True
    assert comparison["output_sha256_identical"] is True
    assert comparison["objective_total_identical"] is True
    assert comparison["exit_code"] == 0


# ---------------------------------------------------------------- 8. 批次汇总


def test_batch_rollup_reaches_terminal_status(case_dir: Path, coordinator_factory) -> None:
    coordinator = coordinator_factory()
    batch = coordinator.submit_batch(
        [_no_request(case_dir, level="L0"), _no_request(case_dir, level="L0")],
        batch_type="BATCH_SWEEP",
        idempotency_key="batch-1",
    )
    batch_id = str(batch["batch_id"])
    assert batch["total_items"] == 2
    assert len(batch["jobs"]) == 2

    for job in batch["jobs"]:
        coordinator.wait_for(str(job["job_id"]), timeout_seconds=300)
    coordinator.poll()

    row = coordinator.get_batch(batch_id)
    assert row["status"] == "SUCCEEDED"
    assert row["finished_at"] is not None

    # 批次幂等键命中时不重复登记
    again = coordinator.submit_batch(
        [_no_request(case_dir, level="L0")], idempotency_key="batch-1"
    )
    assert again["created"] is False
    assert again["batch_id"] == batch_id


# ---------------------------------------------------------------- 9. 失败路径


def test_failed_job_still_writes_manifest(case_dir: Path, coordinator_factory) -> None:
    coordinator = coordinator_factory()
    job = coordinator.submit_job(
        {
            "job_type": "NO_SOLVE",
            "level": "L0",
            "input": {"case_dir": str(case_dir), "scenario": "baseline"},
            # 故意触发编译期 fail-closed：需求超出计划期
            "config": {"period_days": 30, "num_periods": 1, "time_limit_seconds": 10.0},
        }
    )
    final = coordinator.wait_for(str(job["job_id"]), timeout_seconds=300)
    assert final["status"] == "FAILED"
    assert final["error_code"] in ("VALIDATION_FAILED", "WORKER_EXCEPTION")

    manifest = read_manifest(Path(final["manifest_path"]))
    assert missing_manifest_fields(manifest) == []
    assert manifest["status"] == "FAILED"
    assert manifest["kpi_publishable"] is False
    assert manifest["errors_count"] >= 1
    assert manifest["error_message"]


def test_unsupported_job_type_is_rejected(case_dir: Path, coordinator_factory) -> None:
    coordinator = coordinator_factory()
    with pytest.raises(ValueError, match="不支持的 headless 任务类型"):
        coordinator.submit_job({"job_type": "NOPE", "input": {"case_dir": str(case_dir)}})


def test_job_dir_layout_is_per_job(case_dir: Path, coordinator_factory) -> None:
    coordinator = coordinator_factory()
    job = coordinator.submit_job(_no_request(case_dir, level="L0"))
    final = coordinator.wait_for(str(job["job_id"]), timeout_seconds=300)
    job_dir = Path(final["artifact_dir"])

    assert job_dir.parent == coordinator.jobs_dir
    names = {item.name for item in job_dir.iterdir()}
    assert {REQUEST_FILENAME, "result.json", MANIFEST_FILENAME, WORKER_LOG_FILENAME} <= names
    assert (job_dir / "tables").is_dir()

    result = json.loads((job_dir / "result.json").read_text(encoding="utf-8"))
    assert result["job_id"] == job["job_id"]
    assert result["status"] == "SUCCEEDED"
