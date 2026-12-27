"""Phase 3 / 3.3：Anylo Headless Python SDK（``httpx`` + ``pandas``，零新增第三方依赖）。

面向 ``/api/v1/headless/*`` 的类型安全**同步**客户端：

* 支持自定义 ``base_url`` / ``token`` / ``timeout``、上下文管理器，以及注入
  ``httpx.BaseTransport``（便于无端口单测）；
* 输入二选一：``tables``（表名 → 记录列表）或 ``case_path``（案例目录或 ``.zip`` 案例包）；
* 业务异常分层：:class:`AnyloAuthError`（401/403）、:class:`AnyloGateBlockedError`
  （409/422，完整携带单元格级 ``validation_report``）、:class:`AnyloJobFailedError`
  （任务终态非 ``SUCCEEDED``）。

本模块**不做任何本地计算**：所有校验、门禁与求解都在 Headless Server 侧完成，
SDK 只负责传输与结果还原（:meth:`AnyloHeadlessClient.result_to_dataframes`）。
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pandas as pd

from engine.headless.inputs import CASE_TABLE_CSV_FILES

#: 默认服务地址（本机 Headless Server）
DEFAULT_BASE_URL = "http://127.0.0.1:8000"
#: Headless API 前缀
HEADLESS_PREFIX = "/api/v1/headless"
#: 任务终态
TERMINAL_STATUSES: frozenset[str] = frozenset({"SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"})

_CSV_TO_TABLE = {filename: name for name, filename in CASE_TABLE_CSV_FILES.items()}


def _is_loopback_base_url(base_url: str) -> bool:
    """本机回环地址判定（localhost / ::1 / 127.*），与 GraphHopperProvider 同口径。"""
    host = (urlsplit(str(base_url)).hostname or "").lower()
    return host in {"localhost", "::1"} or host.startswith("127.")


# ---------------------------------------------------------------------------
# 异常分层
# ---------------------------------------------------------------------------


class AnyloError(RuntimeError):
    """SDK 基础异常（携带 HTTP 状态码与响应体）。"""

    def __init__(self, message: str, *, status_code: int | None = None, detail: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


class AnyloAuthError(AnyloError):
    """鉴权失败（``401`` / ``403``）。"""


class AnyloGateBlockedError(AnyloError):
    """零 ERROR 硬门禁 / 运行硬门禁 / 输入非法（``409`` / ``422``）。

    ``validation_report`` 为单元格级 ``ValidationReport`` 载荷（存在时）。
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        detail: Any = None,
        validation_report: dict[str, Any] | None = None,
        reason_code: str | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code, detail=detail)
        self.validation_report = validation_report
        self.reason_code = reason_code
        self.error_code = error_code


class AnyloJobFailedError(AnyloError):
    """任务终态非 ``SUCCEEDED``（``FAILED`` / ``CANCELLED`` / ``TIMED_OUT``）。"""

    def __init__(self, message: str, *, job: Mapping[str, Any], result: Any = None) -> None:
        super().__init__(message, status_code=None, detail=result)
        self.job = dict(job)
        self.result = result


# ---------------------------------------------------------------------------
# 输入装载
# ---------------------------------------------------------------------------


def read_case_tables(case_dir: str | Path) -> dict[str, list[dict[str, Any]]]:
    """把案例目录 ``base/*.csv`` 读成 JSON 表字典（表名 → 记录列表）。

    注意：JSON 表字典会**丢失 ``case.yaml`` 里的计划期口径**（``horizon_start`` /
    ``horizon_weeks`` / ``scenario``），因此 :func:`_split_case_input` 对目录输入默认改走
    :func:`pack_case_zip`；本函数仅供显式传 ``tables=`` 的调用方使用。
    """
    base = Path(case_dir) / "base"
    if not base.is_dir():
        base = Path(case_dir)
    tables: dict[str, list[dict[str, Any]]] = {}
    for csv_path in sorted(base.glob("*.csv")):
        name = _CSV_TO_TABLE.get(csv_path.name)
        if not name:
            continue
        frame = pd.read_csv(csv_path, keep_default_na=True)
        tables[name] = json.loads(frame.to_json(orient="records"))
    if not tables:
        raise AnyloError(f"案例目录中未找到可识别的表：{case_dir}")
    return tables


def pack_case_zip(case_dir: str | Path) -> bytes:
    """把案例目录原样打成 ZIP 案例包（保留 ``case.yaml`` / ``base`` / ``scenarios`` / ``no_tables``）。"""
    root = Path(case_dir)
    if not root.is_dir():
        raise AnyloError(f"案例目录不存在：{root}")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                arcname = path.relative_to(root).as_posix()
                archive.write(path, arcname=arcname)
    return buffer.getvalue()


def _split_case_input(
    *, tables: Mapping[str, Any] | None, case_path: str | Path | None
) -> tuple[dict[str, Any] | None, bytes | None]:
    """返回 ``(json_body, zip_bytes)``：案例路径一律走 ZIP 案例包，其余走 JSON 表字典。"""
    if tables is not None and case_path is not None:
        raise AnyloError("tables 与 case_path 只能提供一个")
    if tables is not None:
        return {"tables": dict(tables)}, None
    if case_path is None:
        raise AnyloError("必须提供 tables 或 case_path")
    path = Path(case_path)
    if path.is_file() and path.suffix.lower() == ".zip":
        return None, path.read_bytes()
    if path.is_dir():
        return None, pack_case_zip(path)
    raise AnyloError(f"case_path 必须是案例目录或 .zip 案例包：{path}")


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------


class AnyloHeadlessClient:
    """``/api/v1/headless/*`` 同步客户端。

    参数说明：

    * ``transport``：注入**同步可用**的 :class:`httpx.BaseTransport`（如 ``httpx.MockTransport`` /
      ``httpx.WSGITransport``）；``httpx.ASGITransport`` 是异步专用，注入同步客户端会因缺少
      ``close()`` 报错——ASGI 应用请改用 ``client=`` 注入 ``starlette.testclient.TestClient``；
    * ``client``：直接复用外部 ``httpx.Client``（如 ``TestClient``），此时 SDK 不负责关闭它，
      ``base_url`` / ``timeout`` / 默认头以注入客户端为准，``token`` 仍按请求逐次附带。
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        token: str | None = None,
        timeout: float = 600.0,
        transport: httpx.BaseTransport | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.token = token
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            kwargs: dict[str, Any] = {
                "base_url": self.base_url,
                "timeout": timeout,
                "headers": headers,
                "transport": transport,
            }
            if _is_loopback_base_url(self.base_url):
                # 本机回环不走系统环境变量代理，避免本机开代理软件时访问本地服务报 502
                kwargs["trust_env"] = False
            self._client = httpx.Client(**kwargs)

    # ------------------------------------------------------------------ 生命周期

    def __enter__(self) -> AnyloHeadlessClient:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # ------------------------------------------------------------------ 传输

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        content: bytes | None = None,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        request_headers = dict(headers or {})
        if content is not None:
            request_headers.setdefault("Content-Type", "application/zip")
        if self.token:  # 注入外部客户端时也保证令牌生效
            request_headers.setdefault("Authorization", f"Bearer {self.token}")
        response = self._client.request(
            method,
            f"{HEADLESS_PREFIX}{path}",
            json=json_body,
            content=content,
            params=dict(params or {}) or None,
            headers=request_headers or None,
        )
        if response.status_code >= 400:
            self._raise_for_status(response)
        return response

    @staticmethod
    def _detail_of(response: httpx.Response) -> Any:
        try:
            payload = response.json()
        except ValueError:
            return response.text
        if isinstance(payload, dict) and "detail" in payload:
            return payload["detail"]
        return payload

    def _raise_for_status(self, response: httpx.Response) -> None:
        status = response.status_code
        detail = self._detail_of(response)
        if status in {401, 403}:
            raise AnyloAuthError(f"鉴权失败（HTTP {status}）：{detail}", status_code=status, detail=detail)
        if status in {409, 422}:
            body = detail if isinstance(detail, dict) else {}
            error_code = body.get("error")
            if isinstance(error_code, str) and error_code.startswith("JOB_"):
                raise AnyloJobFailedError(
                    f"任务未成功结束：{error_code}",
                    job=dict(body.get("job") or {}),
                    result=body.get("result"),
                )
            report = body.get("report") or body.get("validation_report")
            raise AnyloGateBlockedError(
                f"被门禁阻断（HTTP {status}）：{body.get('message') or body.get('error') or detail}",
                status_code=status,
                detail=detail,
                validation_report=report if isinstance(report, dict) else None,
                reason_code=body.get("reason_code"),
                error_code=error_code if isinstance(error_code, str) else None,
            )
        raise AnyloError(f"请求失败（HTTP {status}）：{detail}", status_code=status, detail=detail)

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        payload = response.json()
        return payload if isinstance(payload, dict) else {"data": payload}

    # ------------------------------------------------------------------ 无状态校验 / 求解

    def validate(
        self,
        *,
        tables: Mapping[str, Any] | None = None,
        case_path: str | Path | None = None,
        case_id: str | None = None,
        no_tables: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """无状态规范校验（零 ERROR 硬门禁；不通过抛 :class:`AnyloGateBlockedError`）。"""
        body, content = _split_case_input(tables=tables, case_path=case_path)
        if body is not None:
            if case_id:
                body["case_id"] = case_id
            if no_tables:
                body["no_tables"] = dict(no_tables)
        return self._json(self._request("POST", "/validate", json_body=body, content=content))

    def solve_no(
        self,
        *,
        tables: Mapping[str, Any] | None = None,
        case_path: str | Path | None = None,
        level: str = "L0",
        config: Mapping[str, Any] | None = None,
        include_paths: bool = False,
        sync: bool = True,
        timeout_seconds: float | None = None,
        max_threads: int | None = None,
        solver_preference: str | None = None,
        solution_pool_size: int | None = None,
        time_limit_seconds: float | None = None,
        idempotency_key: str | None = None,
        webhook_url: str | None = None,
        case_id: str | None = None,
        no_tables: Mapping[str, Any] | None = None,
        assumption_ledger: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """单次 NO 求解（默认 ``sync=True`` 阻塞等待并返回完整结果）。

        4.2-3：``assumption_ledger`` 为可选内联假设台账（无状态沙盘，不要求入库确认；
        结果显式标注 ``assumption_set_confirmed = false``）。
        """
        body, content = _split_case_input(tables=tables, case_path=case_path)
        scalars: dict[str, Any] = {
            "level": level,
            "include_paths": include_paths,
            "sync": sync,
        }
        if config is not None:
            scalars["config"] = dict(config)
        if assumption_ledger is not None:
            scalars["assumption_ledger"] = dict(assumption_ledger)
        if timeout_seconds is not None:
            scalars["timeout_seconds"] = timeout_seconds
        if max_threads is not None:
            scalars["max_threads"] = max_threads
        if solver_preference is not None:
            scalars["solver_preference"] = solver_preference
        if solution_pool_size is not None:
            scalars["solution_pool_size"] = solution_pool_size
        if time_limit_seconds is not None:
            scalars["time_limit_seconds"] = time_limit_seconds
        if webhook_url is not None:
            scalars["webhook_url"] = webhook_url
        if case_id is not None:
            scalars["case_id"] = case_id
        if no_tables is not None:
            scalars["no_tables"] = dict(no_tables)

        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        if body is not None:
            body.update(scalars)
            return self._json(
                self._request("POST", "/no/solve", json_body=body, headers=headers)
            )
        params = {
            key: (json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value)
            for key, value in scalars.items()
        }
        return self._json(
            self._request("POST", "/no/solve", content=content, params=params, headers=headers)
        )

    def stress_test_des(
        self,
        *,
        tables: Mapping[str, Any] | None = None,
        case_path: str | Path | None = None,
        project_id: str | None = None,
        scenario_id: str | None = None,
        replications: int | None = None,
        seed: int | None = None,
        des_config: Mapping[str, Any] | None = None,
        sync: bool = True,
        timeout_seconds: float | None = None,
        max_threads: int | None = None,
        idempotency_key: str | None = None,
        webhook_url: str | None = None,
    ) -> dict[str, Any]:
        """DES 多 Replication 随机压测（有状态需 ``project_id`` + ``scenario_id``）。"""
        body, content = _split_case_input(tables=tables, case_path=case_path)
        scalars: dict[str, Any] = {"sync": sync}
        if project_id is not None:
            scalars["project_id"] = project_id
        if scenario_id is not None:
            scalars["scenario_id"] = scenario_id
        if replications is not None:
            scalars["replications"] = replications
        if seed is not None:
            scalars["seed"] = seed
        if des_config is not None:
            scalars["des_config"] = dict(des_config)
        if timeout_seconds is not None:
            scalars["timeout_seconds"] = timeout_seconds
        if max_threads is not None:
            scalars["max_threads"] = max_threads
        if webhook_url is not None:
            scalars["webhook_url"] = webhook_url

        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        if body is not None:
            body.update(scalars)
            return self._json(
                self._request("POST", "/des/stress-test", json_body=body, headers=headers)
            )
        params = {
            key: (json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value)
            for key, value in scalars.items()
        }
        return self._json(
            self._request("POST", "/des/stress-test", content=content, params=params, headers=headers)
        )

    # ------------------------------------------------------------------ 批跑

    def create_batch(
        self,
        *,
        project_id: str,
        scenario_id: str,
        level: str = "L0",
        config: Mapping[str, Any] | None = None,
        variants: list[Mapping[str, Any]] | None = None,
        matrix: Mapping[str, list[Any]] | None = None,
        include_paths: bool = False,
        timeout_seconds: float | None = None,
        max_threads: int | None = None,
        idempotency_key: str | None = None,
        webhook_url: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        """提交情景参数矩阵批跑（前置运行硬门禁，零绕过）。

        给出 ``assumption_set_id`` 时额外强制 4.1-2 假设集门禁（版本哈希 + 确认状态）。
        """
        body: dict[str, Any] = {
            "project_id": project_id,
            "scenario_id": scenario_id,
            "level": level,
            "include_paths": include_paths,
        }
        if assumption_set_id is not None:
            body["assumption_set_id"] = assumption_set_id
        if config is not None:
            body["config"] = dict(config)
        if variants:
            body["variants"] = [dict(item) for item in variants]
        if matrix:
            body["matrix"] = {key: list(value) for key, value in matrix.items()}
        if timeout_seconds is not None:
            body["timeout_seconds"] = timeout_seconds
        if max_threads is not None:
            body["max_threads"] = max_threads
        if webhook_url is not None:
            body["webhook_url"] = webhook_url
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._json(self._request("POST", "/batches", json_body=body, headers=headers))

    def get_batch(self, batch_id: str) -> dict[str, Any]:
        """批次总状态、子项进度、横向对比汇总表与帕累托推荐标记。"""
        return self._json(self._request("GET", f"/batches/{batch_id}"))

    def cancel_batch(self, batch_id: str) -> dict[str, Any]:
        """批量取消（运行中子任务真实终止子进程树）。"""
        return self._json(self._request("POST", f"/batches/{batch_id}/cancel"))

    def wait_batch(self, batch_id: str, *, timeout: float = 3600.0, interval: float = 1.0) -> dict[str, Any]:
        """轮询直到批次全部子项进入终态。"""
        deadline = time.monotonic() + float(timeout)
        detail: dict[str, Any] = {}
        while time.monotonic() < deadline:
            detail = self.get_batch(batch_id)
            by_status = dict(detail.get("progress", {}).get("by_status") or {})
            if by_status and not (set(by_status) - TERMINAL_STATUSES):
                return detail
            time.sleep(interval)
        raise AnyloError(f"批次未在 {timeout}s 内全部终态：{detail.get('progress')}")

    # ------------------------------------------------------------------ 4.1-2 假设台账

    def validate_assumption_set(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """无状态沙盘校验假设集载荷（统一 registry 校验 + 版本哈希；不写库、不要求确认）。"""
        return self._json(
            self._request("POST", "/assumptions/validate", json_body=dict(payload))
        )

    def compile_assumption_set(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """4.2-3 无状态台账编译预览（内联台账 → overlay / config + 逐条留痕；零 DB、零求解）。"""
        return self._json(
            self._request("POST", "/assumptions/compile", json_body=dict(payload))
        )

    def get_tradeoff_presets(
        self, params: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """4.2-3 三向经营权衡预设；给出 ``params`` 时物化数值槽位（缺参 ``422``）。"""
        return self._json(
            self._request(
                "POST",
                "/assumptions/tradeoff-presets",
                json_body={} if params is None else {"params": dict(params)},
            )
        )

    def put_assumption_set(
        self,
        assumption_set_id: str,
        payload: Mapping[str, Any],
        *,
        project_id: str,
        scenario_id: str,
    ) -> dict[str, Any]:
        """整集覆盖写入假设集（只写 4.1-2 新增的独立表）。"""
        body = {**dict(payload), "project_id": project_id, "scenario_id": scenario_id}
        return self._json(
            self._request("PUT", f"/assumptions/{assumption_set_id}", json_body=body)
        )

    def get_assumption_set(
        self, assumption_set_id: str, *, project_id: str, scenario_id: str
    ) -> dict[str, Any]:
        """读取假设集三张表 + 版本哈希 + 门禁判定。"""
        return self._json(
            self._request(
                "GET",
                f"/assumptions/{assumption_set_id}",
                params={"project_id": project_id, "scenario_id": scenario_id},
            )
        )

    def confirm_assumption_set(
        self, assumption_set_id: str, *, project_id: str, scenario_id: str
    ) -> dict[str, Any]:
        """确认假设集当前版本（存在 ``ERROR`` 时抛 :class:`AnyloGateBlockedError`）。"""
        return self._json(
            self._request(
                "POST",
                f"/assumptions/{assumption_set_id}/confirm",
                json_body={"project_id": project_id, "scenario_id": scenario_id},
            )
        )

    def evaluate_financial_gap(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        """AOP 缺口评估。

        * 给出 ``assumption_set_id`` → 有状态正式评估（强制版本哈希 + 确认状态，
          未确认 / 确认后被改抛 :class:`AnyloGateBlockedError`，``reason_code`` 为
          ``NOT_CONFIRMED`` / ``DATA_CHANGED``）；
        * 缺省 → 无状态沙盘评估（载荷自带 AOP 目标，输出 ``assumption_set_confirmed = false``）。
        """
        body = dict(payload)
        if assumption_set_id:
            body["project_id"] = project_id
            body["scenario_id"] = scenario_id
            return self._json(
                self._request(
                    "POST", f"/assumptions/{assumption_set_id}/evaluate-gap", json_body=body
                )
            )
        return self._json(self._request("POST", "/assumptions/evaluate-gap", json_body=body))

    # ------------------------------------------------------------------ 4.2-1 GFA 一键入口

    def apply_gfa(
        self,
        payload: Mapping[str, Any] | None = None,
        *,
        project_id: str,
        scenario_id: str,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """GFA 候选点一键写入候选站点与 ``site_facility_options``（不写车道）。

        返回体含 ``plan``（新增行 / 跳过行 / timezone 来源）、``lane_gap``（待补车道显式报错
        与清单）、``writes``（落库结果）与 ``requires_reconfirm``（落库后需重新确认输入版本）。
        ``dry_run=True`` 只输出计划与规范校验结果，不写库。
        """
        body = {**dict(payload or {}), "project_id": project_id, "scenario_id": scenario_id}
        body["dry_run"] = bool(dry_run)
        return self._json(self._request("POST", "/gfa/apply", json_body=body))

    # ------------------------------------------------------------------ 4.2-2 NO → DES 桥接

    def stress_test_des_from_no(
        self,
        no_job_id: str,
        *,
        iteration: int | None = None,
        replications: int | None = None,
        seed: int | None = None,
        des_config: Mapping[str, Any] | None = None,
        dry_run: bool = False,
        sync: bool = True,
        timeout_seconds: float | None = None,
        max_threads: int | None = None,
        idempotency_key: str | None = None,
        webhook_url: str | None = None,
    ) -> dict[str, Any]:
        """对已解 NO 方案一键发起 DES 压测（NO 开闭决策 → 显式 overlay → 过滤站点后编译）。

        ``dry_run=True`` 只返回 overlay / 过滤留痕 / 网络校验结果；``sync=True`` 阻塞等待终态结果
        （OTIF P10/P50/P90 + TTR）；桥接口径缺口（车道缺失 / 需求不可达 / 网络不连通）抛
        :class:`AnyloGateBlockedError`（``422``）。
        """
        body: dict[str, Any] = {
            "no_job_id": no_job_id,
            "dry_run": bool(dry_run),
            "sync": sync,
        }
        if iteration is not None:
            body["iteration"] = int(iteration)
        if replications is not None:
            body["replications"] = int(replications)
        if seed is not None:
            body["seed"] = int(seed)
        if des_config is not None:
            body["des_config"] = dict(des_config)
        if timeout_seconds is not None:
            body["timeout_seconds"] = timeout_seconds
        if max_threads is not None:
            body["max_threads"] = max_threads
        if webhook_url is not None:
            body["webhook_url"] = webhook_url
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._json(
            self._request("POST", "/des/from-no", json_body=body, headers=headers)
        )

    def evaluate_financial_gap_from_jobs(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        """AOP 缺口评估（方案由已解 NO job / 附带 DES job 提供）。

        * 给出 ``assumption_set_id`` → 有状态正式评估（强制版本哈希 + 确认状态，未确认 /
          确认后被改抛 :class:`AnyloGateBlockedError`）；
        * 缺省 → 无状态沙盘评估（载荷自带 AOP 目标，输出 ``assumption_set_confirmed = false``）。
        """
        body = dict(payload)
        if assumption_set_id:
            body["project_id"] = project_id
            body["scenario_id"] = scenario_id
            return self._json(
                self._request(
                    "POST",
                    f"/assumptions/{assumption_set_id}/evaluate-gap-from-jobs",
                    json_body=body,
                )
            )
        return self._json(
            self._request("POST", "/assumptions/evaluate-gap-from-jobs", json_body=body)
        )

    # ------------------------------------------------------------------ 4.3 分权质询与高管简报

    def executive_governance_review(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        """4.3 分权式 AI 质询（只读计算型：仅强制质询、无商业决策硬否决权、不改输入与求解数值）。

        * 给出 ``assumption_set_id`` → 有状态正式质询（job 闭环；未确认 / 确认后被改抛
          :class:`AnyloGateBlockedError`）；
        * 缺省 → 无状态沙盘质询（需显式 ``gap_report``；输出 ``draft=true`` 且
          ``assumption_set_confirmed=false``）。
        """
        body = dict(payload)
        if assumption_set_id:
            body["project_id"] = project_id
            body["scenario_id"] = scenario_id
            return self._json(
                self._request(
                    "POST",
                    f"/assumptions/{assumption_set_id}/executive-review",
                    json_body=body,
                )
            )
        return self._json(self._request("POST", "/governance/executive-review", json_body=body))

    def export_executive_brief(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        """4.3 高管决策简报（``payload["fmt"]`` 取 ``json`` / ``html`` / ``xlsx``）。

        HTML / Excel 产物落服务端 ``exports/briefs/`` 并在 ``artifacts`` 中回传路径；
        有状态入口沿用假设集确认门禁，无状态入口强制草稿态。
        """
        body = dict(payload)
        if assumption_set_id:
            body["project_id"] = project_id
            body["scenario_id"] = scenario_id
            return self._json(
                self._request(
                    "POST",
                    f"/assumptions/{assumption_set_id}/briefs/executive",
                    json_body=body,
                )
            )
        return self._json(self._request("POST", "/briefs/executive", json_body=body))

    # ------------------------------------------------------------------ 任务生命周期

    def get_job(self, job_id: str) -> dict[str, Any]:
        """任务状态、进度、错误码与摘要。"""
        return self._json(self._request("GET", f"/jobs/{job_id}"))

    def wait_job(
        self,
        job_id: str,
        *,
        timeout: float = 3600.0,
        interval: float = 0.5,
        raise_on_failure: bool = True,
    ) -> dict[str, Any]:
        """轮询直到任务终态；``raise_on_failure=True`` 时终态非 ``SUCCEEDED`` 抛异常。"""
        deadline = time.monotonic() + float(timeout)
        job: dict[str, Any] = {}
        while time.monotonic() < deadline:
            job = self.get_job(job_id).get("job") or {}
            if str(job.get("status")) in TERMINAL_STATUSES:
                if raise_on_failure and str(job.get("status")) != "SUCCEEDED":
                    raise AnyloJobFailedError(
                        f"任务 {job_id} 终态为 {job.get('status')}（{job.get('error_code')}）",
                        job=job,
                    )
                return job
            time.sleep(interval)
        raise AnyloError(f"任务 {job_id} 未在 {timeout}s 内进入终态：{job.get('status')}")

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        """触发真实子进程取消（``QUEUED`` 不派发；``RUNNING`` 强杀进程树）。"""
        return self._json(self._request("POST", f"/jobs/{job_id}/cancel"))

    def get_manifest(self, job_id: str) -> dict[str, Any]:
        """不可变 ``run_manifest.json`` 原文（解析为 dict）。"""
        response = self._request("GET", f"/jobs/{job_id}/manifest")
        payload = response.json()
        return payload if isinstance(payload, dict) else {"data": payload}

    def get_result(self, job_id: str, *, include_tables: bool = False) -> dict[str, Any]:
        """结构化求解结果（``include_tables=True`` 时内联结果表与全路径视图）。"""
        return self._json(
            self._request(
                "GET", f"/jobs/{job_id}/result", params={"include_tables": include_tables}
            )
        )

    def result_to_dataframes(
        self, job_id_or_result: str | Mapping[str, Any]
    ) -> dict[str, pd.DataFrame]:
        """把结果表与全路径 4 视图还原成 ``{相对路径: DataFrame}``。

        传 ``job_id`` 时自动带 ``include_tables=true`` 拉取；传结果载荷时需已内联 ``tables``。
        """
        if isinstance(job_id_or_result, str):
            payload: Mapping[str, Any] = self.get_result(job_id_or_result, include_tables=True)
        else:
            payload = job_id_or_result
        tables = payload.get("tables")
        if not isinstance(tables, Mapping):
            raise AnyloError("结果载荷未内联 tables（请用 job_id 或 include_tables=true）")
        return {str(name): pd.DataFrame(rows) for name, rows in tables.items()}


__all__ = [
    "DEFAULT_BASE_URL",
    "HEADLESS_PREFIX",
    "TERMINAL_STATUSES",
    "AnyloAuthError",
    "AnyloError",
    "AnyloGateBlockedError",
    "AnyloHeadlessClient",
    "AnyloJobFailedError",
    "pack_case_zip",
    "read_case_tables",
]
