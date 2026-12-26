"""Phase 3 / 3.1：headless 任务协调器（父进程独占 SQLite 状态表 + 子进程隔离执行）。

设计要点（对标 anyLogistix Server 的无人值守执行底座）：

* **每个任务一个独立子进程**：``subprocess.Popen([sys.executable, "-m",
  "engine.headless.worker_entry", "--job-dir", <任务目录>])``；**不使用**
  ``ThreadPoolExecutor`` 等难以单任务强杀的共享池；
* **父进程独占 SQLite**：状态表（``headless_jobs`` / ``headless_batches`` /
  ``headless_batch_items``）只由协调器读写，子进程只读 ``request.json``、只写自己任务目录，
  以规避 Windows 下 SQLite 写锁冲突（建议状态库与输入案例库使用不同文件）；
* **真实取消与超时强杀**：``cancel_job`` 对 ``QUEUED`` 直接置 ``CANCELLED`` 不再派发；对
  ``RUNNING`` 真正终止**进程树**（Windows ``taskkill /T /F``；POSIX 进程组 ``SIGKILL``），
  回收退出码并置 ``CANCELLED``，不留僵尸；单任务超时自动强杀并置 ``TIMED_OUT``；
* **重启恢复**：协调器启动时把残留的 ``RUNNING`` / ``QUEUED`` 脏任务显式标为 ``FAILED``
  （``error_code=PROCESS_INTERRUPTED``），不静默悬挂；
* **审计兜底**：子进程被强杀 / 崩溃而未落盘 ``run_manifest.json`` 时，由协调器补写一份
  ``CANCELLED`` / ``TIMED_OUT`` / ``FAILED`` 清单（清单本身不可改写，worker 已写则不动）；
* **可选终态回调**（3.2）：构造参数 ``notifier`` 需实现 ``notify_job_terminal`` /
  ``notify_batch_terminal``（见 :class:`engine.headless.webhook.WebhookNotifier`）；
  回调异常只留痕，**绝不改写任务 / 批次状态**。

调度由 :meth:`HeadlessJobCoordinator.poll` 驱动（可由 3.2 的事件循环或
:meth:`start` 的后台线程周期调用），便于确定性测试。
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from engine.headless.manifest import (
    MANIFEST_FILENAME,
    REQUEST_FILENAME,
    WORKER_LOG_FILENAME,
    artifact_entry,
    atomic_write_json,
    build_manifest,
    collect_environment,
    missing_manifest_fields,
    read_manifest,
    verify_artifact_digests,
    write_manifest,
)
from engine.storage.repository import (
    HEADLESS_JOB_TYPES,
    HEADLESS_TERMINAL_STATUSES,
    add_headless_batch_item,
    create_headless_batch,
    create_headless_job,
    fail_stale_headless_jobs,
    find_headless_job_by_idempotency_key,
    get_headless_batch,
    get_headless_job,
    list_headless_batch_items,
    list_headless_jobs,
    update_headless_batch,
    update_headless_job,
)

LOGGER = logging.getLogger("engine.headless.coordinator")

#: 默认单任务超时（秒）
DEFAULT_TIMEOUT_SECONDS = 1800.0

#: 任务目录根（相对 ``runs_dir``）
JOBS_DIRNAME = "headless"

#: 批次终态优先级（越靠前越优先）
_BATCH_FAILURE_PRIORITY: tuple[str, ...] = ("FAILED", "TIMED_OUT", "CANCELLED")


def _as_utc(value: Any) -> datetime | None:
    """把库中读出的时间统一成带时区的 UTC（SQLite 往返可能丢失时区）。"""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: Any) -> str | None:
    moment = _as_utc(value)
    return moment.isoformat() if moment is not None else None


class HeadlessJobCoordinator:
    """headless 任务协调器：提交 / 派发 / 回收 / 取消 / 超时 / 重启恢复。"""

    def __init__(
        self,
        *,
        db_url_or_path: str | Path,
        runs_dir: str | Path,
        max_concurrency: int = 2,
        poll_interval_seconds: float = 0.2,
        python_executable: str | None = None,
        env: Mapping[str, str] | None = None,
        repo_root: str | Path | None = None,
        recover_on_start: bool = True,
        default_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        notifier: Any | None = None,
    ) -> None:
        self._db = db_url_or_path
        self._runs_dir = Path(runs_dir)
        self._jobs_dir = self._runs_dir / JOBS_DIRNAME
        self._max_concurrency = max(1, int(max_concurrency))
        self._poll_interval = float(poll_interval_seconds)
        self._python = python_executable or sys.executable
        self._env = dict(env or {})
        self._repo_root = (
            Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[2]
        )
        self._default_timeout = float(default_timeout_seconds)
        #: 可选终态回调（3.2 Webhook）；异常全吞，绝不影响任务状态
        self._notifier = notifier

        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._batch_ids: set[str] = set()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self._jobs_dir.mkdir(parents=True, exist_ok=True)
        self.recovered_stale_jobs = 0
        if recover_on_start:
            self.recovered_stale_jobs = self.recover_stale_jobs()

    # ------------------------------------------------------------------ 属性

    @property
    def db_url_or_path(self) -> str | Path:
        return self._db

    @property
    def jobs_dir(self) -> Path:
        return self._jobs_dir

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    def job_dir(self, job_id: str) -> Path:
        return self._jobs_dir / str(job_id)

    # ------------------------------------------------------------------ 提交

    def submit_job(
        self,
        request: Mapping[str, Any],
        *,
        job_type: str | None = None,
        idempotency_key: str | None = None,
        timeout_seconds: float | None = None,
        max_threads: int | None = None,
        batch_id: str | None = None,
    ) -> dict[str, Any]:
        """登记一个 ``QUEUED`` 任务并落盘 ``request.json``；幂等键命中时返回既有任务。"""
        req = dict(request or {})
        resolved_type = str(job_type or req.get("job_type") or "")
        if resolved_type not in HEADLESS_JOB_TYPES:
            raise ValueError(f"不支持的 headless 任务类型：{resolved_type}")

        key = idempotency_key if idempotency_key is not None else req.get("idempotency_key")
        key = str(key) if key else None
        if key:
            existing = find_headless_job_by_idempotency_key(self._db, key)
            if existing is not None:
                return {**existing, "created": False}

        timeout = timeout_seconds if timeout_seconds is not None else req.get("timeout_seconds")
        timeout = float(timeout) if timeout is not None else self._default_timeout
        threads = max_threads if max_threads is not None else req.get("max_threads")
        threads = int(threads or 0)

        job_id = str(req.get("job_id") or f"JOB_{uuid.uuid4().hex[:16]}")
        artifact_dir = self.job_dir(job_id)
        manifest_path = artifact_dir / MANIFEST_FILENAME

        row = create_headless_job(
            self._db,
            job_id=job_id,
            job_type=resolved_type,
            batch_id=batch_id,
            idempotency_key=key,
            timeout_seconds=timeout,
            max_threads=threads,
            artifact_dir=str(artifact_dir),
            manifest_path=str(manifest_path),
        )
        if not row.get("created"):
            return row

        normalized = {
            **req,
            "job_id": job_id,
            "job_type": resolved_type,
            "created_at": _iso(row.get("created_at")) or datetime.now(timezone.utc).isoformat(),
            "timeout_seconds": timeout,
            "max_threads": threads,
        }
        atomic_write_json(artifact_dir / REQUEST_FILENAME, normalized)
        return row

    def submit_batch(
        self,
        requests: Sequence[Mapping[str, Any]],
        *,
        batch_type: str = "BATCH_SWEEP",
        idempotency_key: str | None = None,
        timeout_seconds: float | None = None,
        max_threads: int | None = None,
    ) -> dict[str, Any]:
        """登记一个批次并为每个请求登记一个子任务（幂等键按 ``<batch key>:<序号>`` 派生）。"""
        if not requests:
            raise ValueError("批次至少需要一个子任务请求")
        batch_id = f"BATCH_{uuid.uuid4().hex[:16]}"
        row = create_headless_batch(
            self._db,
            batch_id=batch_id,
            batch_type=batch_type,
            total_items=len(requests),
            idempotency_key=str(idempotency_key) if idempotency_key else None,
        )
        if not row.get("created"):
            return row

        jobs: list[dict[str, Any]] = []
        for index, request in enumerate(requests):
            job_key = f"{idempotency_key}:{index}" if idempotency_key else None
            job = self.submit_job(
                request,
                idempotency_key=job_key,
                timeout_seconds=timeout_seconds,
                max_threads=max_threads,
                batch_id=batch_id,
            )
            add_headless_batch_item(
                self._db, batch_id=batch_id, job_id=str(job["job_id"]), sequence=index
            )
            jobs.append(job)
        with self._lock:
            self._batch_ids.add(batch_id)
        return {**row, "jobs": jobs}

    # ------------------------------------------------------------------ 查询

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        return get_headless_job(self._db, job_id)

    def list_jobs(self, *, status: str | None = None, batch_id: str | None = None) -> list[dict[str, Any]]:
        return list_headless_jobs(self._db, status=status, batch_id=batch_id)

    def get_batch(self, batch_id: str) -> dict[str, Any] | None:
        return get_headless_batch(self._db, batch_id)

    def running_job_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._procs)

    # ------------------------------------------------------------------ 终态回调

    def _notify_job(self, job: Mapping[str, Any] | None) -> None:
        """任务进入终态时触发可选回调（Webhook）；任何异常只留痕，不改写任务状态。"""
        notifier = self._notifier
        if notifier is None or not job:
            return
        try:
            notifier.notify_job_terminal(job)
        except Exception:  # noqa: BLE001 - 回调失败绝不把任务改写为 FAILED
            LOGGER.exception("任务终态回调失败 job_id=%s", job.get("job_id"))

    def _notify_batch(self, batch: Mapping[str, Any] | None) -> None:
        notifier = self._notifier
        if notifier is None or not batch:
            return
        try:
            notifier.notify_batch_terminal(batch)
        except Exception:  # noqa: BLE001 - 回调失败绝不改写批次状态
            LOGGER.exception("批次终态回调失败 batch_id=%s", batch.get("batch_id"))

    # ------------------------------------------------------------------ 重启恢复

    def recover_stale_jobs(self) -> int:
        """把残留的 ``QUEUED`` / ``RUNNING`` 脏任务显式标为 ``FAILED``（进程意外中断）。"""
        count = fail_stale_headless_jobs(self._db)
        if count:
            LOGGER.warning("重启恢复：%d 个残留 QUEUED/RUNNING 任务标记为 FAILED", count)
        return count

    # ------------------------------------------------------------------ 调度

    def poll(self) -> None:
        """推进一次调度：回收已退出子进程 → 超时强杀 → 派发排队任务 → 批次汇总。"""
        with self._lock:
            self._reap_finished()
            self._enforce_timeouts()
            self._dispatch_queued()
            self._rollup_batches()

    def start(self) -> None:
        """启动后台调度线程（3.2 服务进程用；测试可直接调 :meth:`poll`）。"""
        with self._lock:
            if self._thread is not None:
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="headless-coordinator", daemon=True
            )
            self._thread.start()

    def stop(self, *, cancel_running: bool = False) -> None:
        """停止后台调度线程；``cancel_running=True`` 时同时取消在跑任务（不留僵尸）。"""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=15)
        with self._lock:
            self._thread = None
            if cancel_running:
                for job_id in list(self._procs):
                    try:
                        self.cancel_job(job_id)
                    except Exception:  # noqa: BLE001
                        LOGGER.exception("取消任务 %s 失败", job_id)
            # 回收已退出的子进程句柄（含被外部强杀的孤儿），避免句柄泄漏
            for job_id, proc in list(self._procs.items()):
                if proc.poll() is not None:
                    self._procs.pop(job_id, None)

    close = stop

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception:  # noqa: BLE001
                LOGGER.exception("调度轮询异常")
            self._stop.wait(self._poll_interval)

    def wait_for(
        self, job_id: str, *, timeout_seconds: float = 300.0, poll_interval: float = 0.1
    ) -> dict[str, Any]:
        """轮询直到任务进入终态；超时抛 :class:`TimeoutError`。"""
        deadline = time.monotonic() + float(timeout_seconds)
        while True:
            self.poll()
            job = self.get_job(job_id)
            if job is not None and job["status"] in HEADLESS_TERMINAL_STATUSES:
                return job
            if time.monotonic() >= deadline:
                raise TimeoutError(f"等待任务 {job_id} 进入终态超时（{timeout_seconds}s）")
            time.sleep(poll_interval)

    # ------------------------------------------------------------------ 派发与回收

    def _child_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in self._env.items()})
        existing = env.get("PYTHONPATH") or ""
        env["PYTHONPATH"] = (
            f"{self._repo_root}{os.pathsep}{existing}" if existing else str(self._repo_root)
        )
        return env

    def _spawn(self, job: Mapping[str, Any]) -> subprocess.Popen[bytes]:
        job_dir = Path(str(job["artifact_dir"]))
        job_dir.mkdir(parents=True, exist_ok=True)
        command = [
            self._python,
            "-m",
            "engine.headless.worker_entry",
            "--job-dir",
            str(job_dir),
        ]
        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        log_handle = (job_dir / WORKER_LOG_FILENAME).open("ab")
        try:
            return subprocess.Popen(  # noqa: S603
                command,
                cwd=str(self._repo_root),
                env=self._child_env(),
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
        finally:
            log_handle.close()

    def _dispatch_queued(self) -> None:
        capacity = self._max_concurrency - len(self._procs)
        if capacity <= 0:
            return
        queued = list_headless_jobs(self._db, status="QUEUED")
        for job in queued[:capacity]:
            job_id = str(job["job_id"])
            job_dir = Path(str(job["artifact_dir"]))
            if not (job_dir / REQUEST_FILENAME).is_file():
                self._fail_job(
                    job,
                    error_code="REQUEST_MISSING",
                    error_message=f"任务目录缺少 {REQUEST_FILENAME}，无法派发",
                )
                continue
            try:
                proc = self._spawn(job)
            except Exception as exc:  # noqa: BLE001
                self._fail_job(
                    job,
                    error_code="SPAWN_FAILED",
                    error_message=f"拉起子进程失败：{type(exc).__name__}: {exc}",
                )
                continue
            self._procs[job_id] = proc
            update_headless_job(
                self._db,
                job_id,
                status="RUNNING",
                pid=int(proc.pid),
                started_at=datetime.now(timezone.utc),
            )
            LOGGER.info("派发任务 job_id=%s pid=%s", job_id, proc.pid)

    def _fail_job(self, job: Mapping[str, Any], *, error_code: str, error_message: str) -> None:
        job_id = str(job["job_id"])
        now = datetime.now(timezone.utc)
        updated = update_headless_job(
            self._db,
            job_id,
            status="FAILED",
            pid=None,
            finished_at=now,
            error_code=error_code,
            error_message=error_message,
        )
        self._write_parent_manifest(
            job,
            status="FAILED",
            error_code=error_code,
            error_message=error_message,
            exit_code=None,
            finished_at=now,
        )
        self._note_batch(str(job.get("batch_id") or ""))
        self._notify_job(updated or job)

    def _reap_finished(self) -> None:
        for job_id, proc in list(self._procs.items()):
            returncode = proc.poll()
            if returncode is None:
                continue
            self._procs.pop(job_id, None)
            self._finalize_from_worker(job_id, int(returncode))

    def _finalize_from_worker(self, job_id: str, returncode: int) -> None:
        job = get_headless_job(self._db, job_id)
        if job is None:
            return
        job_dir = Path(str(job["artifact_dir"]))
        manifest_path = job_dir / MANIFEST_FILENAME
        status = "FAILED"
        error_code: str | None = None
        error_message: str | None = None

        if manifest_path.is_file():
            try:
                manifest = read_manifest(manifest_path)
            except Exception as exc:  # noqa: BLE001
                manifest = {}
                error_code = "MANIFEST_UNREADABLE"
                error_message = f"run_manifest.json 读取失败：{exc}"
            if manifest:
                missing = missing_manifest_fields(manifest)
                problems = verify_artifact_digests(job_dir, manifest)
                status = str(manifest.get("status") or "FAILED")
                if missing:
                    status = "FAILED"
                    error_code = "MANIFEST_INCOMPLETE"
                    error_message = f"run_manifest 缺少强制字段：{missing}"
                elif problems:
                    status = "FAILED"
                    error_code = "ARTIFACT_DIGEST_MISMATCH"
                    error_message = "；".join(problems)
                elif returncode not in (0, 1):
                    status = "FAILED"
                    error_code = "WORKER_EXIT_ABNORMAL"
                    error_message = f"子进程异常退出（退出码 {returncode}）"
                elif returncode == 1 and status == "SUCCEEDED":
                    status = "FAILED"
                    error_code = "WORKER_EXIT_NONZERO"
                    error_message = "清单记为 SUCCEEDED，但子进程退出码为 1"
                elif returncode == 0 and status != "SUCCEEDED":
                    status = "FAILED"
                    error_code = "WORKER_STATUS_MISMATCH"
                    error_message = f"子进程退出码 0，但清单状态为 {status}"
                else:
                    error_code = manifest.get("error_code")
                    error_message = manifest.get("error_message")
        else:
            error_code = "WORKER_NO_MANIFEST"
            error_message = f"子进程退出码 {returncode}，未落盘 {MANIFEST_FILENAME}"

        finished_at = datetime.now(timezone.utc)
        updated = update_headless_job(
            self._db,
            job_id,
            status=status,
            pid=None,
            finished_at=finished_at,
            error_code=error_code,
            error_message=error_message,
        )
        if not manifest_path.is_file():
            self._write_parent_manifest(
                job,
                status="FAILED",
                error_code=error_code,
                error_message=error_message,
                exit_code=returncode,
                finished_at=finished_at,
            )
        LOGGER.info("回收任务 job_id=%s status=%s exit=%s", job_id, status, returncode)
        self._note_batch(str(job.get("batch_id") or ""))
        self._notify_job(updated or job)

    def _enforce_timeouts(self) -> None:
        now = datetime.now(timezone.utc)
        for job_id, proc in list(self._procs.items()):
            job = get_headless_job(self._db, job_id)
            if job is None:
                continue
            started_at = _as_utc(job.get("started_at"))
            timeout = job.get("timeout_seconds")
            if started_at is None or timeout is None:
                continue
            if now < started_at + timedelta(seconds=float(timeout)):
                continue
            self._procs.pop(job_id, None)
            exit_code = self._terminate(proc)
            error_message = (
                f"任务超时（{float(timeout)}s）已被强杀，退出码 {exit_code}"
            )
            updated = update_headless_job(
                self._db,
                job_id,
                status="TIMED_OUT",
                pid=None,
                finished_at=now,
                error_code="TIMEOUT",
                error_message=error_message,
            )
            self._write_parent_manifest(
                job,
                status="TIMED_OUT",
                error_code="TIMEOUT",
                error_message=error_message,
                exit_code=exit_code,
                finished_at=now,
            )
            LOGGER.warning("任务超时强杀 job_id=%s pid=%s", job_id, proc.pid)
            self._note_batch(str(job.get("batch_id") or ""))
            self._notify_job(updated or job)

    # ------------------------------------------------------------------ 取消

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        """取消任务：``QUEUED`` 直接置 ``CANCELLED`` 不派发；``RUNNING`` 强杀进程树后置 ``CANCELLED``。"""
        with self._lock:
            job = get_headless_job(self._db, job_id)
            if job is None:
                raise KeyError(f"headless 任务不存在：{job_id}")
            status = str(job["status"])
            if status in HEADLESS_TERMINAL_STATUSES:
                return {**job, "cancelled": False}

            now = datetime.now(timezone.utc)
            if status == "QUEUED":
                error_code = "CANCELLED_BEFORE_DISPATCH"
                error_message = "排队中被取消，未派发子进程"
                exit_code: int | None = None
            else:
                proc = self._procs.pop(job_id, None)
                if proc is not None:
                    exit_code = self._terminate(proc)
                    error_code = "CANCELLED"
                    error_message = f"运行中被取消，子进程树已强杀，退出码 {exit_code}"
                else:
                    exit_code = None
                    error_code = "CANCELLED_NO_PROCESS"
                    error_message = "运行中任务未持有子进程句柄（协调器异常），已直接置为 CANCELLED"

            updated = update_headless_job(
                self._db,
                job_id,
                status="CANCELLED",
                pid=None,
                finished_at=now,
                error_code=error_code,
                error_message=error_message,
            )
            self._write_parent_manifest(
                job,
                status="CANCELLED",
                error_code=error_code,
                error_message=error_message,
                exit_code=exit_code,
                finished_at=now,
            )
            self._note_batch(str(job.get("batch_id") or ""))
            self._notify_job(updated or job)
            return {**(updated or job), "cancelled": True, "exit_code": exit_code}

    def _terminate(self, proc: subprocess.Popen[bytes]) -> int | None:
        """强杀子进程**及其派生的求解器/辅助进程**，回收退出码。"""
        if proc.poll() is not None:
            return int(proc.returncode)
        pid = proc.pid
        if os.name == "nt":
            subprocess.run(  # noqa: S603
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
        try:
            return int(proc.wait(timeout=15))
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                return int(proc.wait(timeout=10))
            except subprocess.TimeoutExpired:  # pragma: no cover - 极端兜底
                return proc.returncode

    # ------------------------------------------------------------------ 清单兜底

    def _write_parent_manifest(
        self,
        job: Mapping[str, Any],
        *,
        status: str,
        error_code: str | None,
        error_message: str | None,
        exit_code: int | None,
        finished_at: datetime,
    ) -> None:
        """子进程未落盘清单时（取消 / 超时 / 崩溃）由协调器补写；已存在则保持不可变。"""
        job_dir = Path(str(job["artifact_dir"]))
        manifest_path = job_dir / MANIFEST_FILENAME
        if manifest_path.exists():
            return
        job_dir.mkdir(parents=True, exist_ok=True)
        started_at = _as_utc(job.get("started_at"))
        created_at = _as_utc(job.get("created_at"))
        elapsed = (
            max(0.0, (finished_at - started_at).total_seconds()) if started_at is not None else 0.0
        )
        artifact_files = []
        request_path = job_dir / REQUEST_FILENAME
        if request_path.is_file():
            artifact_files.append(artifact_entry(job_dir, REQUEST_FILENAME))
        try:
            manifest = build_manifest(
                job_id=str(job["job_id"]),
                job_type=str(job["job_type"]),
                status=status,
                created_at=_iso(created_at) or finished_at.isoformat(),
                started_at=_iso(started_at),
                finished_at=finished_at.isoformat(),
                elapsed_seconds=elapsed,
                input_sha256=None,
                config_sha256=None,
                output_sha256=None,
                solver_name=None,
                solver_version=None,
                is_mip=None,
                mip_gap=None,
                seed=None,
                timeout_seconds=job.get("timeout_seconds"),
                max_threads=job.get("max_threads"),
                kpi_publishable=False,
                kpi_gate_reason=f"任务未完成（{status}），KPI 不可发布",
                warnings_count=0,
                errors_count=1 if error_message else 0,
                artifact_files=artifact_files,
                environment=collect_environment(self._repo_root),
                error_code=error_code,
                error_message=error_message,
                exit_code=exit_code,
            )
            write_manifest(job_dir, manifest)
        except FileExistsError:  # pragma: no cover - 并发兜底
            LOGGER.warning("run_manifest 已存在，跳过补写：%s", manifest_path)
        except Exception:  # noqa: BLE001
            LOGGER.exception("补写 run_manifest 失败：%s", manifest_path)

    # ------------------------------------------------------------------ 批次汇总

    def _note_batch(self, batch_id: str) -> None:
        if batch_id:
            with self._lock:
                self._batch_ids.add(batch_id)

    def _rollup_batches(self) -> None:
        with self._lock:
            batch_ids = sorted(self._batch_ids)
        for batch_id in batch_ids:
            try:
                self._rollup_batch(batch_id)
            except Exception:  # noqa: BLE001
                LOGGER.exception("批次汇总失败：%s", batch_id)

    def _rollup_batch(self, batch_id: str) -> None:
        batch = get_headless_batch(self._db, batch_id)
        if batch is None:
            with self._lock:
                self._batch_ids.discard(batch_id)
            return
        if str(batch["status"]) in HEADLESS_TERMINAL_STATUSES:
            return
        items = list_headless_batch_items(self._db, batch_id)
        jobs = [get_headless_job(self._db, str(item["job_id"])) for item in items]
        jobs = [job for job in jobs if job is not None]
        if not jobs:
            return
        statuses = [str(job["status"]) for job in jobs]
        started = [moment for moment in (_as_utc(job.get("started_at")) for job in jobs) if moment]
        finished = [
            moment for moment in (_as_utc(job.get("finished_at")) for job in jobs) if moment
        ]

        if all(status in HEADLESS_TERMINAL_STATUSES for status in statuses):
            if all(status == "SUCCEEDED" for status in statuses):
                status = "SUCCEEDED"
            else:
                status = next(
                    (name for name in _BATCH_FAILURE_PRIORITY if name in statuses), "FAILED"
                )
            updated = update_headless_batch(
                self._db,
                batch_id,
                status=status,
                total_items=len(jobs),
                started_at=min(started) if started else None,
                finished_at=max(finished) if finished else datetime.now(timezone.utc),
            )
            self._notify_batch(updated or {**batch, "status": status})
            return

        status = "RUNNING" if any(item in ("RUNNING",) for item in statuses) else "QUEUED"
        update_headless_batch(
            self._db,
            batch_id,
            status=status,
            total_items=len(jobs),
            started_at=min(started) if started else None,
        )
