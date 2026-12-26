"""Phase 3 / 3.2：headless 终态 Webhook 回调（后台异步、最多 3 次指数退避）。

口径：

* 只允许 ``http://`` / ``https://`` 目标；其余 scheme 直接拒绝（不投递）；
* 带超时、**最多 3 次尝试**（指数退避 ``backoff * 2**(n-1)``），仅 2xx 视为成功；
* 注册信息持久化在 ``<runs_dir>/headless/_webhooks/<key>.json``，投递结果独立追加到
  ``<key>.deliveries.jsonl``（**不改写任务状态表**）；
* **Webhook 失败绝不把已成功的求解任务改写为 ``FAILED``**：本模块只读任务行，
  任何异常都在投递线程内吞掉并留痕。
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("engine.headless.webhook")

#: 注册信息与投递日志所在子目录（相对 ``<runs_dir>/headless``）
WEBHOOK_DIRNAME = "_webhooks"
WEBHOOK_CONFIG_FILENAME = "webhook.json"
DELIVERY_LOG_SUFFIX = ".deliveries.jsonl"

ALLOWED_SCHEMES: tuple[str, ...] = ("http", "https")
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_SECONDS = 0.5

#: 终态（与 ``engine.storage.repository.HEADLESS_TERMINAL_STATUSES`` 一致）
TERMINAL_STATUSES: frozenset[str] = frozenset({"SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"})


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_webhook_url(url: str) -> str:
    """校验回调地址（仅 ``http`` / ``https`` 且含主机名）。"""
    text = str(url or "").strip()
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise ValueError(f"webhook_url 仅允许 http/https，实际为：{url!r}")
    if not parsed.netloc:
        raise ValueError(f"webhook_url 缺少主机名：{url!r}")
    return text


@dataclass(frozen=True)
class WebhookAttempt:
    """单次投递尝试的结果。"""

    attempt: int
    ok: bool
    status_code: int | None
    error: str | None
    elapsed_seconds: float
    at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def deliver_webhook(
    url: str,
    payload: Mapping[str, Any],
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    opener: Any = None,
    sleep: Any = time.sleep,
) -> dict[str, Any]:
    """同步投递一次回调，返回 ``{"delivered", "url", "attempts", "error"}``。"""
    target = validate_webhook_url(url)
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    open_url = opener or urllib.request.urlopen
    attempts: list[dict[str, Any]] = []
    last_error: str | None = None

    for attempt in range(1, max(1, int(max_attempts)) + 1):
        started = time.monotonic()
        status_code: int | None = None
        error: str | None = None
        try:
            request = urllib.request.Request(  # noqa: S310 - scheme 已白名单校验
                target, data=body, headers={"Content-Type": "application/json"}, method="POST"
            )
            with open_url(request, timeout=float(timeout_seconds)) as response:
                status_code = int(getattr(response, "status", 0) or 0)
                if 200 <= status_code < 300:
                    attempts.append(
                        WebhookAttempt(
                            attempt, True, status_code, None, time.monotonic() - started, utc_now_iso()
                        ).to_dict()
                    )
                    return {"delivered": True, "url": target, "attempts": attempts, "error": None}
                error = f"HTTP {status_code}"
        except urllib.error.HTTPError as exc:  # 4xx/5xx
            status_code = int(exc.code)
            error = f"HTTP {status_code}"
        except Exception as exc:  # noqa: BLE001 - 目标不可达 / 超时 / DNS 等一律留痕重试
            error = f"{type(exc).__name__}: {exc}"

        last_error = error
        attempts.append(
            WebhookAttempt(
                attempt, False, status_code, error, time.monotonic() - started, utc_now_iso()
            ).to_dict()
        )
        if attempt < max(1, int(max_attempts)):
            sleep(float(backoff_seconds) * (2 ** (attempt - 1)))

    return {"delivered": False, "url": target, "attempts": attempts, "error": last_error}


def job_terminal_payload(job: Mapping[str, Any]) -> dict[str, Any]:
    """任务终态回调载荷（只读任务行，不含大体积结果）。"""
    job_id = str(job.get("job_id") or "")
    return {
        "event": "job.terminal",
        "job_id": job_id,
        "batch_id": job.get("batch_id"),
        "job_type": job.get("job_type"),
        "status": job.get("status"),
        "error_code": job.get("error_code"),
        "error_message": job.get("error_message"),
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "manifest_path": f"/api/v1/headless/jobs/{job_id}/manifest",
        "result_path": f"/api/v1/headless/jobs/{job_id}/result",
    }


def batch_terminal_payload(batch: Mapping[str, Any]) -> dict[str, Any]:
    """批次终态回调载荷。"""
    batch_id = str(batch.get("batch_id") or "")
    return {
        "event": "batch.terminal",
        "batch_id": batch_id,
        "batch_type": batch.get("batch_type"),
        "status": batch.get("status"),
        "total_items": batch.get("total_items"),
        "created_at": batch.get("created_at"),
        "started_at": batch.get("started_at"),
        "finished_at": batch.get("finished_at"),
        "batch_path": f"/api/v1/headless/batches/{batch_id}",
    }


class WebhookNotifier:
    """终态回调注册与后台投递（异常全吞，绝不影响任务状态）。"""

    def __init__(
        self,
        *,
        registry_dir: str | Path,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
        opener: Any = None,
        sleep: Any = time.sleep,
    ) -> None:
        self._dir = Path(registry_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._timeout = float(timeout_seconds)
        self._max_attempts = int(max_attempts)
        self._backoff = float(backoff_seconds)
        self._opener = opener
        self._sleep = sleep
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    # ------------------------------------------------------------------ 注册

    @property
    def registry_dir(self) -> Path:
        return self._dir

    def _config_path(self, key: str) -> Path:
        return self._dir / f"{key}.json"

    def _log_path(self, key: str) -> Path:
        return self._dir / f"{key}{DELIVERY_LOG_SUFFIX}"

    def register(self, key: str, url: str) -> Path:
        """登记 ``key``（job_id / batch_id）的回调地址。"""
        target = validate_webhook_url(url)
        path = self._config_path(str(key))
        path.write_text(
            json.dumps({"key": str(key), "url": target, "registered_at": utc_now_iso()}, ensure_ascii=False),
            encoding="utf-8",
        )
        return path

    def target(self, key: str) -> str | None:
        path = self._config_path(str(key))
        if not path.is_file():
            return None
        try:
            return str(json.loads(path.read_text(encoding="utf-8")).get("url") or "") or None
        except Exception:  # noqa: BLE001 - 注册文件损坏按未配置处理
            return None

    def deliveries(self, key: str) -> list[dict[str, Any]]:
        """读取某 key 的历史投递记录（独立日志，不参与任务状态）。"""
        path = self._log_path(str(key))
        if not path.is_file():
            return []
        records: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:  # pragma: no cover - 半截行忽略
                continue
        return records

    # ------------------------------------------------------------------ 投递

    def _append_log(self, key: str, record: Mapping[str, Any]) -> None:
        path = self._log_path(str(key))
        with self._lock:
            with path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, default=str))
                handle.write("\n")

    def deliver_now(self, key: str, payload: Mapping[str, Any]) -> dict[str, Any] | None:
        """同步投递（测试与排障用）；未登记回调时返回 ``None``。"""
        url = self.target(key)
        if not url:
            return None
        outcome = deliver_webhook(
            url,
            payload,
            timeout_seconds=self._timeout,
            max_attempts=self._max_attempts,
            backoff_seconds=self._backoff,
            opener=self._opener,
            sleep=self._sleep,
        )
        self._append_log(str(key), {"at": utc_now_iso(), "payload": dict(payload), **outcome})
        return outcome

    def notify(self, key: str, payload: Mapping[str, Any]) -> None:
        """后台线程投递；任何异常都只留痕，不抛给调用方。"""
        if not self.target(key):
            return

        def _run() -> None:
            try:
                self.deliver_now(key, payload)
            except Exception:  # noqa: BLE001 - 回调失败绝不影响任务状态
                LOGGER.exception("webhook 投递异常 key=%s", key)

        thread = threading.Thread(target=_run, name=f"headless-webhook-{key}", daemon=True)
        with self._lock:
            self._threads.append(thread)
        thread.start()

    def notify_job_terminal(self, job: Mapping[str, Any]) -> None:
        if str(job.get("status") or "") not in TERMINAL_STATUSES:
            return
        job_id = str(job.get("job_id") or "")
        if job_id:
            self.notify(job_id, job_terminal_payload(job))

    def notify_batch_terminal(self, batch: Mapping[str, Any]) -> None:
        if str(batch.get("status") or "") not in TERMINAL_STATUSES:
            return
        batch_id = str(batch.get("batch_id") or "")
        if batch_id:
            self.notify(batch_id, batch_terminal_payload(batch))

    def wait_idle(self, timeout: float = 30.0) -> None:
        """等待已派发的投递线程结束（测试用）。"""
        deadline = time.monotonic() + float(timeout)
        with self._lock:
            threads = list(self._threads)
        for thread in threads:
            remaining = max(0.0, deadline - time.monotonic())
            thread.join(timeout=remaining)
