"""Phase 3 / 3.1 必测场景**实跑**与证据落盘（真实子进程，真实强杀）。

本脚本在临时工作区里用 :class:`engine.headless.coordinator.HeadlessJobCoordinator`
真实跑完 3.1 的必测场景，并把**清单与日志摘要**复制到本目录（``manifests/`` / ``logs/``），
汇总写出 ``headless-scenarios.json`` 与 ``headless-scenarios.md``。

场景与 3.1 验收门槛一一对应：

① 3.0 纯分销采购闭合 + 既有 CTS / 指纹守护回归（跑 3.0 与 3.1 新增单测，并引用
   ``docs/evidence/phase3/3.0-path-reconstructor/`` 已落盘证据）；
② 真实子进程取消（运行中 ``cancel_job`` → ``CANCELLED``、进程树确实退出、后续队列不被阻塞）；
③ 真实子进程超时（1.5s 短超时 → 自动强杀 + ``TIMED_OUT`` + 落盘 ``run_manifest.json``）；
④ 并发上限 ``max_concurrency=2`` 提交 4 个任务 + 相同 ``idempotency_key`` 重复提交；
⑤ 可复现性：同一真实 NO（L0 / L2 / L3）各跑两次，核验 ``input_sha256`` / ``output_sha256`` /
   目标值逐位一致，并用 ``verify_deterministic_rerun`` 独立复跑核验；
⑥ Q8-A 旧库副本三向验证（调用同目录 ``verify_q8a_headless_tables_three_way.py``）。

另外记录红线核验：``engine/no/kernel.py`` 行数、``tests/test_engine_decoupling.py`` 结果、
``ruff check .`` 结果。

只读约束：``cases/`` 与 ``output/project.sqlite`` 都不被改动（案例用临时副本，Q8-A 用临时副本）。
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
EVIDENCE_DIR = Path(__file__).resolve().parent
MANIFEST_DIR = EVIDENCE_DIR / "manifests"
LOG_DIR = EVIDENCE_DIR / "logs"
CASE_SOURCE = ROOT / "cases" / "benchmarks" / "bm_t1_single_chain"

sys.path.insert(0, str(ROOT))

from engine.headless.coordinator import HeadlessJobCoordinator  # noqa: E402
from engine.headless.manifest import (  # noqa: E402
    MANIFEST_FILENAME,
    WORKER_LOG_FILENAME,
    missing_manifest_fields,
    read_manifest,
    verify_artifact_digests,
    verify_deterministic_rerun,
)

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
PYTEST_TARGETS = (
    "tests/test_headless_manifest.py",
    "tests/test_headless_coordinator.py",
    "tests/test_no_path_reconstructor_direct_supply.py",
    "tests/test_no_assumptions_refresh.py",
    "tests/test_engine_decoupling.py",
    "tests/test_no_l3_engine.py",
    "tests/test_no_cutover_compiler_l3.py",
    "tests/test_no_cutover_s5_supplier_direct_supply.py",
    "tests/test_no_cutover_adapter.py",
    "tests/test_no_cutover_2_5c_fixes.py",
    "tests/test_no_cutover_q8a.py",
    "tests/test_no_cutover_iis.py",
    "tests/test_no_postprocess_kpi_gate.py",
    "tests/test_p33_run_gate.py",
)

failures: list[str] = []
report: dict[str, Any] = {
    "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "repo_root": str(ROOT),
    "scenarios": {},
}


def check(condition: bool, message: str) -> None:
    if not condition:
        failures.append(message)
        print(f"  [FAIL] {message}")
    else:
        print(f"  [ok] {message}")


# ---------------------------------------------------------------- 工具


def build_case_dir(target: Path) -> Path:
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
                [line_id, "1", "3", "160.0", "1.0", "1000.0", "40.0", "50.0", "True", "0.0", "0.0"]
            )
        )
    (target / "base" / "production_shift_tiers.csv").write_text(
        "\n".join(rows) + "\n", encoding="utf-8"
    )
    return target


def no_request(case_dir: Path, *, level: str = "L0", **extra: Any) -> dict[str, Any]:
    request: dict[str, Any] = {
        "job_type": "NO_SOLVE",
        "level": level,
        "input": {"case_dir": str(case_dir), "scenario": "baseline"},
        "config": {"period_days": 30, "num_periods": 6, "time_limit_seconds": 30.0},
        "max_threads": 2,
    }
    request.update(extra)
    return request


def pid_alive(pid: int) -> bool:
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


def wait_until(predicate: Callable[[], bool], *, timeout: float = 60.0, interval: float = 0.1) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def wait_pid_gone(pid: int, *, timeout: float = 20.0) -> bool:
    return wait_until(lambda: not pid_alive(pid), timeout=timeout)


def archive_job(job: dict[str, Any], *, tag: str) -> dict[str, Any]:
    """把任务的清单与日志尾部复制进证据目录，返回摘要。"""
    job_dir = Path(str(job["artifact_dir"]))
    manifest_path = job_dir / MANIFEST_FILENAME
    summary: dict[str, Any] = {
        "job_id": job["job_id"],
        "tag": tag,
        "status": job["status"],
        "error_code": job.get("error_code"),
        "artifact_dir": str(job_dir),
    }
    if manifest_path.is_file():
        manifest = read_manifest(manifest_path)
        target = MANIFEST_DIR / f"{tag}-{job['job_id']}.run_manifest.json"
        shutil.copyfile(manifest_path, target)
        summary.update(
            {
                "manifest_file": str(target.relative_to(ROOT)).replace("\\", "/"),
                "manifest_missing_fields": missing_manifest_fields(manifest),
                "manifest_status": manifest.get("status"),
                "solve_status": manifest.get("solve_status"),
                "level": manifest.get("level"),
                "input_sha256": manifest.get("input_sha256"),
                "config_sha256": manifest.get("config_sha256"),
                "output_sha256": manifest.get("output_sha256"),
                "objective_total": manifest.get("objective_total"),
                "solver_name": manifest.get("solver_name"),
                "solver_version": manifest.get("solver_version"),
                "is_mip": manifest.get("is_mip"),
                "mip_gap": manifest.get("mip_gap"),
                "seed": manifest.get("seed"),
                "timeout_seconds": manifest.get("timeout_seconds"),
                "max_threads": manifest.get("max_threads"),
                "kpi_publishable": manifest.get("kpi_publishable"),
                "kpi_gate_reason": manifest.get("kpi_gate_reason"),
                "warnings_count": manifest.get("warnings_count"),
                "errors_count": manifest.get("errors_count"),
                "artifact_files": [item.get("path") for item in manifest.get("artifact_files") or ()],
                "git_commit": manifest.get("git_commit"),
                "python_version": manifest.get("python_version"),
                "anylo_version": manifest.get("anylo_version"),
                "elapsed_seconds": manifest.get("elapsed_seconds"),
                "exit_code": manifest.get("exit_code"),
                "artifact_digest_problems": verify_artifact_digests(job_dir, manifest),
            }
        )
    log_path = job_dir / WORKER_LOG_FILENAME
    if log_path.is_file():
        text = log_path.read_text(encoding="utf-8", errors="replace")
        target_log = LOG_DIR / f"{tag}-{job['job_id']}.worker.log"
        target_log.write_text(text, encoding="utf-8")
        summary["log_file"] = str(target_log.relative_to(ROOT)).replace("\\", "/")
        summary["log_tail"] = text.strip().splitlines()[-5:]
    return summary


def run_command(
    command: list[str], *, timeout: float = 1800.0, log_path: Path | None = None
) -> dict[str, Any]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    started = time.monotonic()
    completed = subprocess.run(  # noqa: S603
        command,
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if log_path is not None:
        log_path.write_text(
            "$ "
            + " ".join(command)
            + f"\nexit_code={completed.returncode}\n\n--- stdout ---\n{completed.stdout}"
            + f"\n--- stderr ---\n{completed.stderr}\n",
            encoding="utf-8",
        )
    return {
        "command": command,
        "exit_code": int(completed.returncode),
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "log_file": (
            str(log_path.relative_to(ROOT)).replace("\\", "/") if log_path is not None else None
        ),
        "stdout_tail": (completed.stdout or "").strip().splitlines()[-25:],
        "stderr_tail": (completed.stderr or "").strip().splitlines()[-15:],
    }


# ---------------------------------------------------------------- 场景


def scenario_cancel(case_dir: Path, workspace: Path) -> None:
    print("\n== 场景 ② 真实子进程取消（进程树强杀 + 不阻塞后续队列）==")
    coordinator = HeadlessJobCoordinator(
        db_url_or_path=workspace / "cancel.sqlite",
        runs_dir=workspace / "runs-cancel",
        max_concurrency=1,
        poll_interval_seconds=0.05,
    )
    try:
        held = coordinator.submit_job(
            no_request(case_dir, hold_seconds=180, hold_child=True), timeout_seconds=900.0
        )
        held_id = str(held["job_id"])
        queued = coordinator.submit_job(no_request(case_dir), timeout_seconds=900.0)
        queued_id = str(queued["job_id"])

        running = wait_until(
            lambda: (
                coordinator.poll() or True
            )  # noqa: B015 - poll 推进派发，返回值无意义
            and (coordinator.get_job(held_id) or {}).get("status") == "RUNNING",
            timeout=90,
        )
        check(running, "受控阻塞任务进入 RUNNING")
        worker_pid = int((coordinator.get_job(held_id) or {}).get("pid") or 0)
        log_path = Path(held["artifact_dir"]) / WORKER_LOG_FILENAME
        got_child = wait_until(
            lambda: bool(
                HOLD_CHILD_PATTERN.search(log_path.read_text(encoding="utf-8", errors="replace"))
            ),
            timeout=90,
        )
        check(got_child, "worker 已派生辅助子进程（用于验证杀进程树）")
        child_pid = int(
            HOLD_CHILD_PATTERN.search(log_path.read_text(encoding="utf-8")).group(1)  # type: ignore[union-attr]
        )
        check(pid_alive(worker_pid), f"worker 进程存活（pid={worker_pid}）")
        check(pid_alive(child_pid), f"派生进程存活（pid={child_pid}）")
        check(
            (coordinator.get_job(queued_id) or {}).get("status") == "QUEUED",
            "并发上限 1 下后续任务处于 QUEUED（排队未被阻塞前先验证排队态）",
        )

        cancelled = coordinator.cancel_job(held_id)
        check(cancelled["status"] == "CANCELLED", "cancel_job 后状态为 CANCELLED")
        check(cancelled.get("cancelled") is True, "cancel_job 返回 cancelled=True")
        check(cancelled.get("exit_code") is not None, "已回收子进程退出码")
        check(cancelled.get("pid") is None, "DB 中 pid 已清空")
        check(wait_pid_gone(worker_pid), f"worker 进程已退出（pid={worker_pid}）")
        check(wait_pid_gone(child_pid), f"派生进程已退出（pid={child_pid}），无僵尸")

        held_row = coordinator.get_job(held_id) or {}
        queued_final = coordinator.wait_for(queued_id, timeout_seconds=600)
        check(queued_final["status"] == "SUCCEEDED", "取消后排队任务正常派发并成功")

        report["scenarios"]["cancel"] = {
            "worker_pid": worker_pid,
            "child_pid": child_pid,
            "cancelled_job": archive_job(held_row, tag="cancel"),
            "followup_job": archive_job(queued_final, tag="cancel-followup"),
        }
    finally:
        coordinator.stop(cancel_running=True)


def scenario_timeout(case_dir: Path, workspace: Path) -> None:
    print("\n== 场景 ③ 真实子进程超时（1.5s 短超时自动强杀）==")
    coordinator = HeadlessJobCoordinator(
        db_url_or_path=workspace / "timeout.sqlite",
        runs_dir=workspace / "runs-timeout",
        max_concurrency=2,
        poll_interval_seconds=0.05,
    )
    try:
        job = coordinator.submit_job(
            no_request(case_dir, hold_seconds=180), timeout_seconds=1.5
        )
        job_id = str(job["job_id"])
        final = coordinator.wait_for(job_id, timeout_seconds=180)
        check(final["status"] == "TIMED_OUT", "超时任务状态为 TIMED_OUT")
        check(final["error_code"] == "TIMEOUT", "error_code=TIMEOUT")
        check(final["pid"] is None, "DB 中 pid 已清空")
        check(coordinator.running_job_ids() == [], "协调器不再持有子进程")

        job_dir = Path(final["artifact_dir"])
        manifest = read_manifest(job_dir / MANIFEST_FILENAME)
        check(missing_manifest_fields(manifest) == [], "超时清单强制字段齐全")
        check(manifest["status"] == "TIMED_OUT", "清单 status=TIMED_OUT")
        check(manifest["exit_code"] is not None, "清单记录了强杀退出码")
        check(manifest["kpi_publishable"] is False, "超时任务 KPI 不可发布")

        report["scenarios"]["timeout"] = {
            "timeout_seconds": 1.5,
            "job": archive_job(final, tag="timeout"),
        }
    finally:
        coordinator.stop(cancel_running=True)


def scenario_concurrency_and_idempotency(case_dir: Path, workspace: Path) -> None:
    print("\n== 场景 ④ 并发上限 2 + 幂等键 ==")
    coordinator = HeadlessJobCoordinator(
        db_url_or_path=workspace / "concurrency.sqlite",
        runs_dir=workspace / "runs-concurrency",
        max_concurrency=2,
        poll_interval_seconds=0.05,
    )
    try:
        jobs = [
            coordinator.submit_job(no_request(case_dir, hold_seconds=1.0), timeout_seconds=900.0)
            for _ in range(4)
        ]
        job_ids = [str(job["job_id"]) for job in jobs]

        max_running = 0
        max_queued = 0
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            coordinator.poll()
            statuses = [str(row["status"]) for row in coordinator.list_jobs()]
            max_running = max(max_running, statuses.count("RUNNING"))
            max_queued = max(max_queued, statuses.count("QUEUED"))
            if all(
                status in ("SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT")
                for status in statuses
            ):
                break
            time.sleep(0.05)

        check(max_running == 2, f"并发上限被遵守（观测最大并发 {max_running}）")
        check(max_queued >= 1, f"出现排队（观测最大排队 {max_queued}）")
        finals = [coordinator.get_job(job_id) or {} for job_id in job_ids]
        check(
            all(row.get("status") == "SUCCEEDED" for row in finals),
            "4 个任务全部 SUCCEEDED",
        )

        first = coordinator.submit_job(no_request(case_dir), idempotency_key="idem-evidence")
        second = coordinator.submit_job(no_request(case_dir), idempotency_key="idem-evidence")
        check(first["created"] is True, "首次提交创建任务")
        check(second["created"] is False, "相同幂等键重复提交不新建")
        check(second["job_id"] == first["job_id"], "重复提交返回同一 job_id")
        job_count_before = len(coordinator.list_jobs())
        coordinator.wait_for(str(first["job_id"]), timeout_seconds=600)
        check(
            len(coordinator.list_jobs()) == job_count_before,
            "幂等重复提交未新增任务行（不重复求解）",
        )

        report["scenarios"]["concurrency_and_idempotency"] = {
            "max_concurrency": 2,
            "submitted": 4,
            "observed_max_running": max_running,
            "observed_max_queued": max_queued,
            "jobs": [archive_job(row, tag=f"concurrency-{index}") for index, row in enumerate(finals)],
            "idempotency": {
                "key": "idem-evidence",
                "first_job_id": first["job_id"],
                "second_job_id": second["job_id"],
                "second_created": second["created"],
                "job_rows_after": len(coordinator.list_jobs()),
            },
        }
    finally:
        coordinator.stop(cancel_running=True)


def scenario_reproducibility(case_dir: Path, workspace: Path) -> None:
    print("\n== 场景 ⑤ 可复现性（L0 / L2 / L3 各跑两次 + 独立复跑核验）==")
    coordinator = HeadlessJobCoordinator(
        db_url_or_path=workspace / "repro.sqlite",
        runs_dir=workspace / "runs-repro",
        max_concurrency=2,
        poll_interval_seconds=0.05,
    )
    try:
        levels: dict[str, Any] = {}
        for level in ("L0", "L2", "L3"):
            first = coordinator.submit_job(no_request(case_dir, level=level), timeout_seconds=900.0)
            second = coordinator.submit_job(no_request(case_dir, level=level), timeout_seconds=900.0)
            first_final = coordinator.wait_for(str(first["job_id"]), timeout_seconds=900)
            second_final = coordinator.wait_for(str(second["job_id"]), timeout_seconds=900)
            check(
                first_final["status"] == "SUCCEEDED" and second_final["status"] == "SUCCEEDED",
                f"{level} 两次运行均 SUCCEEDED",
            )

            manifest_a = read_manifest(Path(first_final["manifest_path"]))
            manifest_b = read_manifest(Path(second_final["manifest_path"]))
            check(
                missing_manifest_fields(manifest_a) == []
                and missing_manifest_fields(manifest_b) == [],
                f"{level} 两次清单强制字段齐全",
            )
            check(
                manifest_a["input_sha256"] == manifest_b["input_sha256"],
                f"{level} input_sha256 逐位一致",
            )
            check(
                manifest_a["output_sha256"] == manifest_b["output_sha256"],
                f"{level} output_sha256 逐位一致",
            )
            check(
                manifest_a["objective_total"] == manifest_b["objective_total"],
                f"{level} 核心目标值一致",
            )

            comparison = verify_deterministic_rerun(
                Path(first_final["manifest_path"]),
                work_dir=workspace / f"rerun-{level}",
            )
            check(comparison["identical"] is True, f"{level} 独立复跑核验通过")
            check(comparison["exit_code"] == 0, f"{level} 复跑子进程退出码 0")

            levels[level] = {
                "first": archive_job(first_final, tag=f"repro-{level}-a"),
                "second": archive_job(second_final, tag=f"repro-{level}-b"),
                "rerun": comparison,
            }
        report["scenarios"]["reproducibility"] = levels
    finally:
        coordinator.stop(cancel_running=True)


def scenario_q8a() -> None:
    print("\n== 场景 ⑥ Q8-A 旧库副本三向验证 ==")
    script = EVIDENCE_DIR / "verify_q8a_headless_tables_three_way.py"
    result = run_command([sys.executable, str(script)], timeout=900)
    report["scenarios"]["q8a"] = {"command": result}
    check(result["exit_code"] == 0, "Q8-A 三向验证脚本退出码 0")
    report_path = EVIDENCE_DIR / "q8a-headless-tables-three-way.json"
    if report_path.is_file():
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        report["scenarios"]["q8a"]["passed"] = payload.get("passed")
        report["scenarios"]["q8a"]["failures"] = payload.get("failures")
        check(payload.get("passed") is True, "Q8-A 三向验证 passed=true")
        check(not payload.get("failures"), "Q8-A 三向验证 failures 为空")


def scenario_regressions() -> None:
    print("\n== 场景 ① 新增单测 + NO / 门禁 / 解耦核心回归 + ruff ==")
    pytest_result = run_command(
        [sys.executable, "-m", "pytest", *PYTEST_TARGETS, "-o", "addopts=", "-q"],
        timeout=3600,
        log_path=EVIDENCE_DIR / "pytest-core-regression.txt",
    )
    report["scenarios"]["regressions"] = {"pytest": pytest_result, "targets": list(PYTEST_TARGETS)}
    check(pytest_result["exit_code"] == 0, "新增单测与核心回归全部通过")

    ruff_result = run_command(
        [sys.executable, "-m", "ruff", "check", "."],
        timeout=900,
        log_path=EVIDENCE_DIR / "ruff-check.txt",
    )
    if ruff_result["exit_code"] not in (0, 1) and "No module named ruff" in " ".join(
        ruff_result["stderr_tail"]
    ):
        ruff_result = run_command(["ruff", "check", "."], timeout=900)
    report["scenarios"]["regressions"]["ruff"] = ruff_result
    check(ruff_result["exit_code"] == 0, "ruff check . 全绿")

    kernel_lines = len((ROOT / "engine" / "no" / "kernel.py").read_text(encoding="utf-8").splitlines())
    report["scenarios"]["regressions"]["kernel_lines"] = kernel_lines
    check(kernel_lines < 400, f"kernel.py 行数 {kernel_lines} < 400")

    phase3_0 = EVIDENCE_DIR.parent / "3.0-path-reconstructor"
    referenced = {}
    for name in (
        "alx-cts-engine-reconstruct.json",
        "reconciliation-no-only-verify.json",
    ):
        path = phase3_0 / name
        if path.is_file():
            referenced[name] = str(path.relative_to(ROOT)).replace("\\", "/")
    report["scenarios"]["regressions"]["phase3_0_evidence"] = referenced
    check(bool(referenced), "3.0 证据文件已落盘（CTS 113 路径对账 + NO-only 锁定对账）")


# ---------------------------------------------------------------- 输出


def write_outputs() -> None:
    report["failures"] = failures
    report["passed"] = not failures
    json_path = EVIDENCE_DIR / "headless-scenarios.json"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )

    lines: list[str] = [
        "# Phase 3 / 3.1 必测场景实跑报告（真实子进程）",
        "",
        f"- 生成时间（UTC）：{report['generated_at_utc']}",
        f"- 结论：**{'通过' if report['passed'] else '未通过'}**"
        + ("" if report["passed"] else f"（失败 {len(failures)} 项）"),
        f"- 清单与日志摘要：`manifests/`、`logs/`（同目录）",
        "",
        "## ② 真实子进程取消",
        "",
    ]
    cancel = report["scenarios"].get("cancel") or {}
    if cancel:
        lines += [
            f"- worker pid `{cancel['worker_pid']}` / 派生 pid `{cancel['child_pid']}`：均已退出",
            f"- 被取消任务：`{cancel['cancelled_job']['job_id']}` → "
            f"`{cancel['cancelled_job']['status']}`"
            f"（error_code `{cancel['cancelled_job'].get('error_code')}`）",
            f"- 后续排队任务：`{cancel['followup_job']['job_id']}` → "
            f"`{cancel['followup_job']['status']}`（取消后正常派发）",
            f"- 清单：`{cancel['cancelled_job'].get('manifest_file')}`",
            "",
        ]
    timeout = report["scenarios"].get("timeout") or {}
    if timeout:
        job = timeout["job"]
        lines += [
            "## ③ 真实子进程超时",
            "",
            f"- 超时阈值：{timeout['timeout_seconds']}s；任务 `{job['job_id']}` → `{job['status']}`"
            f"（error_code `{job.get('error_code')}`）",
            f"- 清单：`{job.get('manifest_file')}`（exit_code `{job.get('exit_code')}`）",
            "",
        ]
    concurrency = report["scenarios"].get("concurrency_and_idempotency") or {}
    if concurrency:
        lines += [
            "## ④ 并发与幂等",
            "",
            f"- 提交 {concurrency['submitted']} 个任务、并发上限 {concurrency['max_concurrency']}："
            f"观测最大并发 {concurrency['observed_max_running']}、最大排队 "
            f"{concurrency['observed_max_queued']}",
            f"- 幂等键 `{concurrency['idempotency']['key']}`：首次 `{concurrency['idempotency']['first_job_id']}`，"
            f"重复提交返回 `{concurrency['idempotency']['second_job_id']}`"
            f"（created={concurrency['idempotency']['second_created']}），"
            f"任务行数 {concurrency['idempotency']['job_rows_after']}",
            "",
        ]
    repro = report["scenarios"].get("reproducibility") or {}
    if repro:
        lines += ["## ⑤ 可复现性", "", "| 层级 | input_sha256 | output_sha256 | 目标值 | 独立复跑 |", "| --- | --- | --- | --- | --- |"]
        for level, item in repro.items():
            first = item["first"]
            lines.append(
                f"| {level} | `{str(first.get('input_sha256'))[:16]}…` | "
                f"`{str(first.get('output_sha256'))[:16]}…` | {first.get('objective_total')} | "
                f"{'一致' if item['rerun']['identical'] else '不一致'} |"
            )
        lines.append("")
    q8a = report["scenarios"].get("q8a") or {}
    lines += [
        "## ⑥ Q8-A 旧库副本三向验证",
        "",
        f"- 脚本退出码 {q8a.get('command', {}).get('exit_code')}；passed=`{q8a.get('passed')}`；"
        f"failures=`{q8a.get('failures')}`",
        "- 报告：`docs/evidence/phase3/3.1-worker-manifest/q8a-headless-tables-three-way.md`",
        "",
    ]
    regressions = report["scenarios"].get("regressions") or {}
    if regressions:
        pytest_tail = regressions["pytest"]["stdout_tail"]
        lines += [
            "## ① 新增单测 + 核心回归 + ruff + 红线",
            "",
            f"- pytest（{len(regressions['targets'])} 个文件）退出码 "
            f"{regressions['pytest']['exit_code']}，耗时 {regressions['pytest']['elapsed_seconds']}s"
            f"（完整输出：`{regressions['pytest'].get('log_file')}`）",
            f"- ruff check . 退出码 {regressions['ruff']['exit_code']}"
            f"（完整输出：`{regressions['ruff'].get('log_file')}`）",
            f"- `engine/no/kernel.py` 行数：{regressions['kernel_lines']}（红线 < 400）",
            f"- 3.0 证据引用：{regressions.get('phase3_0_evidence')}",
            "",
            "```",
            *pytest_tail,
            "```",
            "",
        ]
    if failures:
        lines += ["## 失败项", ""] + [f"- {item}" for item in failures] + [""]

    (EVIDENCE_DIR / "headless-scenarios.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="headless-evidence-"))
    print("workspace:", workspace)
    case_dir = build_case_dir(workspace / "case")

    scenario_cancel(case_dir, workspace)
    scenario_timeout(case_dir, workspace)
    scenario_concurrency_and_idempotency(case_dir, workspace)
    scenario_reproducibility(case_dir, workspace)
    scenario_q8a()
    scenario_regressions()

    write_outputs()
    print("\n结论:", "通过" if not failures else f"未通过（{len(failures)} 项）")
    for item in failures:
        print(" -", item)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
