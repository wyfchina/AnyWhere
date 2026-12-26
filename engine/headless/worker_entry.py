"""Phase 3 / 3.1：headless 任务**子进程入口**。

由协调器以 ``subprocess.Popen([sys.executable, "-m", "engine.headless.worker_entry",
"--job-dir", <任务目录>])`` 拉起，**每个任务一个独立子进程**（不使用共享线程池，
以便单任务真正强杀）。子进程只读 ``request.json``、只写自己任务目录下的产物，
**不写 SQLite 状态表**。

退出码：``0`` = 任务成功落盘（``status=SUCCEEDED``）；``1`` = 任务失败但已落盘
``result.json`` 与 ``run_manifest.json``；``2`` = 请求无法读取（未落盘清单，由父进程兜底）。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

from engine.headless.jobs import JobExecutionError, execute_request
from engine.headless.manifest import (
    MANIFEST_FILENAME,
    REQUEST_FILENAME,
    RESULT_FILENAME,
    artifact_entry,
    atomic_write_json,
    build_manifest,
    collect_environment,
    utc_now_iso,
    write_manifest,
)

LOGGER = logging.getLogger("engine.headless.worker")


def _error_payload(request: dict[str, Any], error_code: str, message: str) -> dict[str, Any]:
    return {
        "job_type": str(request.get("job_type") or ""),
        "level": request.get("level"),
        "input_source": request.get("input"),
        "status": "FAILED",
        "solve_status": None,
        "input_sha256": None,
        "config_sha256": None,
        "output_sha256": None,
        "objective_total": None,
        "solver_name": None,
        "solver_version": None,
        "is_mip": None,
        "mip_gap": None,
        "seed": None,
        "kpi_publishable": False,
        "kpi_gate_reason": "任务失败，KPI 不可发布",
        "warnings": [],
        "errors": [message],
        "summary": {},
        "artifact_rel_paths": [],
        "error_code": error_code,
        "error_message": message,
    }


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m engine.headless.worker_entry",
        description="执行一个 headless 任务并落盘 result.json 与 run_manifest.json",
    )
    parser.add_argument("--job-dir", required=True, help="任务专属目录（含 request.json）")
    parser.add_argument("--rerun-of", default="", help="确定性复跑时指向原 job_id")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    args = _parse_args(argv)
    job_dir = Path(args.job_dir).resolve()
    request_path = job_dir / REQUEST_FILENAME

    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("读取 %s 失败：%s", request_path, exc)
        return 2
    if not isinstance(request, dict):
        LOGGER.error("%s 顶层必须是 JSON 对象", request_path)
        return 2

    job_id = str(request.get("job_id") or "")
    job_type = str(request.get("job_type") or "")
    created_at = str(request.get("created_at") or "")
    timeout_seconds = request.get("timeout_seconds")
    max_threads = request.get("max_threads")
    started_at = utc_now_iso()
    monotonic_start = time.monotonic()
    environment = collect_environment()

    LOGGER.info("任务开始 job_id=%s job_type=%s", job_id, job_type)

    try:
        payload = execute_request(request, job_dir=job_dir)
        job_status = "SUCCEEDED"
        error_code: str | None = None
        error_message: str | None = None
    except JobExecutionError as exc:
        payload = _error_payload(request, exc.error_code, exc.message)
        job_status = "FAILED"
        error_code = exc.error_code
        error_message = exc.message
        LOGGER.error("任务失败 error_code=%s：%s", error_code, error_message)
    except (ValueError, KeyError) as exc:
        message = f"{type(exc).__name__}: {exc}"
        payload = _error_payload(request, "VALIDATION_FAILED", message)
        job_status = "FAILED"
        error_code = "VALIDATION_FAILED"
        error_message = message
        LOGGER.error("任务校验失败：%s", message)
    except BaseException as exc:  # noqa: BLE001 - 兜底：任何异常都要落盘清单
        message = f"{type(exc).__name__}: {exc}"
        payload = _error_payload(request, "WORKER_EXCEPTION", message)
        job_status = "FAILED"
        error_code = "WORKER_EXCEPTION"
        error_message = message
        LOGGER.exception("任务异常终止：%s", message)

    finished_at = utc_now_iso()
    elapsed_seconds = time.monotonic() - monotonic_start

    result_payload = {
        **payload,
        "job_id": job_id,
        "job_type": job_type,
        "status": job_status,
        "created_at": created_at,
        "started_at": started_at,
        "finished_at": finished_at,
        "elapsed_seconds": elapsed_seconds,
    }
    try:
        atomic_write_json(job_dir / RESULT_FILENAME, result_payload)
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("写 result.json 失败：%s", exc)
        job_status = "FAILED"
        error_code = error_code or "RESULT_WRITE_FAILED"
        error_message = error_message or f"写 result.json 失败：{exc}"

    rel_paths = [REQUEST_FILENAME, RESULT_FILENAME]
    rel_paths.extend(str(item) for item in (payload.get("artifact_rel_paths") or ()))
    artifact_files = [
        artifact_entry(job_dir, rel) for rel in rel_paths if (job_dir / rel).is_file()
    ]

    warnings = [str(item) for item in (payload.get("warnings") or ())]
    errors = [str(item) for item in (payload.get("errors") or ())]
    if error_message and error_message not in errors:
        errors.append(error_message)

    manifest = build_manifest(
        job_id=job_id,
        job_type=job_type,
        status=job_status,
        created_at=created_at or started_at,
        started_at=started_at,
        finished_at=finished_at,
        elapsed_seconds=elapsed_seconds,
        input_sha256=payload.get("input_sha256"),
        config_sha256=payload.get("config_sha256"),
        output_sha256=payload.get("output_sha256"),
        solver_name=payload.get("solver_name"),
        solver_version=payload.get("solver_version"),
        is_mip=payload.get("is_mip"),
        mip_gap=payload.get("mip_gap"),
        seed=payload.get("seed"),
        timeout_seconds=None if timeout_seconds is None else float(timeout_seconds),
        max_threads=None if max_threads is None else int(max_threads),
        kpi_publishable=payload.get("kpi_publishable"),
        kpi_gate_reason=payload.get("kpi_gate_reason"),
        warnings_count=len(warnings),
        errors_count=len(errors),
        artifact_files=artifact_files,
        environment=environment,
        objective_total=payload.get("objective_total"),
        solve_status=payload.get("solve_status"),
        level=payload.get("level"),
        input_source=payload.get("input_source"),
        error_code=error_code,
        error_message=error_message,
        rerun_of=str(args.rerun_of) or None,
    )
    try:
        write_manifest(job_dir, manifest)
    except FileExistsError:
        LOGGER.warning("%s 已存在，保持不可变（不覆盖）", MANIFEST_FILENAME)
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("写 %s 失败：%s", MANIFEST_FILENAME, exc)
        return 1

    LOGGER.info(
        "任务结束 job_id=%s status=%s elapsed=%.3fs",
        job_id,
        job_status,
        elapsed_seconds,
    )
    return 0 if job_status == "SUCCEEDED" else 1


if __name__ == "__main__":  # pragma: no cover - 子进程入口
    raise SystemExit(main())
