"""Phase 3：Headless Server 与可编程底座（3.1 切片）。

本包提供无人值守执行底座：

* :mod:`engine.headless.coordinator` —— ``HeadlessJobCoordinator``：父进程独占 SQLite 状态表，
  每个任务派发一个独立子进程（可真实取消 / 超时强杀 / 重启恢复）；
* :mod:`engine.headless.worker_entry` —— 子进程入口（``python -m engine.headless.worker_entry``）；
* :mod:`engine.headless.jobs` —— 各任务类型的执行体（NO 求解 / 校验、DES 压测、参数扫描）；
* :mod:`engine.headless.manifest` —— 不可变审计清单 ``run_manifest.json`` 与确定性复跑核验；
* :mod:`engine.headless.auth` —— ``ANYLO_API_TOKENS`` 鉴权策略（3.2 路由依赖注入）；
* :mod:`engine.headless.inputs` —— 3.2 无状态输入物化（JSON / ZIP）、bundle 视图与批跑变体 overlay；
* :mod:`engine.headless.validation` —— 3.2 零 ``ERROR`` 硬门禁的统一校验组合；
* :mod:`engine.headless.webhook` —— 3.2 终态 Webhook 回调（后台异步、最多 3 次指数退避）。

3.2 挂 ``/api/v1/headless/*`` OpenAPI 路由，3.3 提供 CLI / SDK / MCP Server。
"""

from typing import Any

from engine.headless.auth import (
    ANYLO_API_TOKENS_ENV,
    LOOPBACK_HOSTS,
    ApiTokenPolicy,
    AuthDecision,
    extract_bearer_token,
)
from engine.headless.coordinator import DEFAULT_TIMEOUT_SECONDS, HeadlessJobCoordinator
from engine.headless.inputs import (
    CASE_TABLE_CSV_FILES,
    NO_TABLES_FILENAME,
    BundleView,
    InputMaterializeError,
    apply_variant_overlay,
    extract_case_zip,
    materialize_case_dir,
    read_no_tables,
    write_no_tables,
)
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
from engine.headless.validation import report_payload, validate_case_inputs
from engine.headless.webhook import (
    WebhookNotifier,
    deliver_webhook,
    validate_webhook_url,
)

__all__ = [
    "ANYLO_API_TOKENS_ENV",
    "CASE_TABLE_CSV_FILES",
    "DEFAULT_TIMEOUT_SECONDS",
    "LOOPBACK_HOSTS",
    "MANIFEST_FILENAME",
    "MANIFEST_VERSION",
    "NO_TABLES_FILENAME",
    "REQUEST_FILENAME",
    "REQUIRED_MANIFEST_FIELDS",
    "RESULT_FILENAME",
    "WORKER_LOG_FILENAME",
    "ApiTokenPolicy",
    "AuthDecision",
    "BundleView",
    "HeadlessJobCoordinator",
    "InputMaterializeError",
    "JobExecutionError",
    "WebhookNotifier",
    "apply_variant_overlay",
    "atomic_write_json",
    "build_manifest",
    "collect_environment",
    "deliver_webhook",
    "execute_request",
    "extract_bearer_token",
    "extract_case_zip",
    "materialize_case_dir",
    "missing_manifest_fields",
    "read_manifest",
    "read_no_tables",
    "report_payload",
    "validate_case_inputs",
    "validate_webhook_url",
    "verify_artifact_digests",
    "verify_deterministic_rerun",
    "write_manifest",
    "write_no_tables",
    # 3.3 SDK（惰性导出：避免 worker 子进程启动时加载 httpx / pandas）
    "AnyloAuthError",
    "AnyloError",
    "AnyloGateBlockedError",
    "AnyloHeadlessClient",
    "AnyloJobFailedError",
]

#: 3.3 SDK 符号 → 所属模块（惰性加载）
_SDK_EXPORTS = {
    "AnyloAuthError": "engine.headless.client",
    "AnyloError": "engine.headless.client",
    "AnyloGateBlockedError": "engine.headless.client",
    "AnyloHeadlessClient": "engine.headless.client",
    "AnyloJobFailedError": "engine.headless.client",
}


def __getattr__(name: str) -> Any:
    """按需加载 3.3 SDK 符号（``from engine.headless import AnyloHeadlessClient``）。"""
    module_name = _SDK_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    return getattr(importlib.import_module(module_name), name)
