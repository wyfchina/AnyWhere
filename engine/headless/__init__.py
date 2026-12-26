"""Phase 3：Headless Server 与可编程底座（3.1 切片）。

本包提供无人值守执行底座：

* :mod:`engine.headless.coordinator` —— ``HeadlessJobCoordinator``：父进程独占 SQLite 状态表，
  每个任务派发一个独立子进程（可真实取消 / 超时强杀 / 重启恢复）；
* :mod:`engine.headless.worker_entry` —— 子进程入口（``python -m engine.headless.worker_entry``）；
* :mod:`engine.headless.jobs` —— 各任务类型的执行体（NO 求解 / 校验、DES 压测、参数扫描）；
* :mod:`engine.headless.manifest` —— 不可变审计清单 ``run_manifest.json`` 与确定性复跑核验；
* :mod:`engine.headless.auth` —— 3.2 路由的 ``ANYLO_API_TOKENS`` 鉴权策略预留。

3.2 再挂 ``/api/v1/headless/*`` OpenAPI 路由，3.3 提供 CLI / SDK / MCP Server。
"""

from engine.headless.auth import (
    ANYLO_API_TOKENS_ENV,
    LOOPBACK_HOSTS,
    ApiTokenPolicy,
    AuthDecision,
    extract_bearer_token,
)
from engine.headless.coordinator import DEFAULT_TIMEOUT_SECONDS, HeadlessJobCoordinator
from engine.headless.jobs import JobExecutionError, execute_request
from engine.headless.manifest import (
    MANIFEST_FILENAME,
    MANIFEST_VERSION,
    REQUEST_FILENAME,
    REQUIRED_MANIFEST_FIELDS,
    RESULT_FILENAME,
    WORKER_LOG_FILENAME,
    atomic_write_json,
    build_manifest,
    collect_environment,
    missing_manifest_fields,
    read_manifest,
    verify_artifact_digests,
    verify_deterministic_rerun,
    write_manifest,
)

__all__ = [
    "ANYLO_API_TOKENS_ENV",
    "DEFAULT_TIMEOUT_SECONDS",
    "LOOPBACK_HOSTS",
    "MANIFEST_FILENAME",
    "MANIFEST_VERSION",
    "REQUEST_FILENAME",
    "REQUIRED_MANIFEST_FIELDS",
    "RESULT_FILENAME",
    "WORKER_LOG_FILENAME",
    "ApiTokenPolicy",
    "AuthDecision",
    "HeadlessJobCoordinator",
    "JobExecutionError",
    "atomic_write_json",
    "build_manifest",
    "collect_environment",
    "execute_request",
    "extract_bearer_token",
    "missing_manifest_fields",
    "read_manifest",
    "verify_artifact_digests",
    "verify_deterministic_rerun",
    "write_manifest",
]
