"""Phase 3 / 3.3：Anylo Headless CLI（纯标准库 ``argparse``，零新增第三方依赖）。

两种后端（命令行语义完全一致，硬门禁口径复用 3.1/3.2 底座，**零绕过**）：

* **本地直连**（默认）：进程内直接用 :class:`HeadlessJobCoordinator` + 与 API 端点同一套
  硬门禁（零 ``ERROR`` 门禁 / P3.3 运行硬门禁），不经 HTTP；
* **远程服务**（``--server`` / ``ANYLO_SERVER_URL``）：走 3.3 SDK 调用运行中的 Headless Server。

入口：``anylo ...``（``pyproject.toml`` 的 ``[project.scripts]``）或 ``python -m engine.headless.cli ...``。

退出码：``0`` 成功；``1`` 运行期错误；``2`` 参数错误；``3`` 被门禁阻断（校验 ERROR / 运行门禁）；
``4`` 鉴权失败；``5`` 任务终态非 ``SUCCEEDED``。
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_GATE = 3
EXIT_AUTH = 4
EXIT_JOB = 5


# ---------------------------------------------------------------------------
# 异常与错误归一
# ---------------------------------------------------------------------------


class CliError(RuntimeError):
    """CLI 统一异常（带退出码与可选单元格级校验报告）。"""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = EXIT_ERROR,
        detail: Mapping[str, Any] | None = None,
        report: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.detail = dict(detail or {})
        self.report = dict(report) if isinstance(report, Mapping) else None


def _error_from_http(status_code: int, detail: Any) -> CliError:
    """把 API 侧 ``HTTPException(status_code, detail)`` 归一成 :class:`CliError`。"""
    body = dict(detail) if isinstance(detail, Mapping) else {"message": str(detail)}
    error_code = str(body.get("error") or "")
    report = body.get("report") if isinstance(body.get("report"), Mapping) else None
    if status_code in {401, 403}:
        exit_code = EXIT_AUTH
    elif error_code.startswith("JOB_"):
        exit_code = EXIT_JOB
    elif status_code in {409, 422}:
        exit_code = EXIT_GATE
    else:
        exit_code = EXIT_ERROR
    message = str(body.get("message") or error_code or f"HTTP {status_code}")
    return CliError(message, exit_code=exit_code, detail=body, report=report)


def _error_from_sdk(exc: Exception) -> CliError:
    """把 SDK 异常归一成 :class:`CliError`（保持退出码语义与本地模式一致）。"""
    from engine.headless.client import (
        AnyloAuthError,
        AnyloGateBlockedError,
        AnyloJobFailedError,
    )

    if isinstance(exc, AnyloAuthError):
        return CliError(str(exc), exit_code=EXIT_AUTH, detail={"error": "AUTH"})
    if isinstance(exc, AnyloJobFailedError):
        return CliError(
            str(exc),
            exit_code=EXIT_JOB,
            detail={"error": f"JOB_{exc.job.get('status')}", "job": exc.job},
        )
    if isinstance(exc, AnyloGateBlockedError):
        return _error_from_http(int(exc.status_code or 422), exc.detail or {"message": str(exc)})
    return CliError(str(exc), exit_code=EXIT_ERROR)


def _format_issues(report: Mapping[str, Any]) -> list[str]:
    """把单元格级 ``ValidationReport`` 渲染成可定位的文本行。"""
    lines: list[str] = []
    for issue in report.get("issues") or ():
        if not isinstance(issue, Mapping):
            continue
        location = ".".join(
            str(part)
            for part in (
                issue.get("table"),
                issue.get("row_id") if issue.get("row_id") is not None else issue.get("row_index"),
                issue.get("field"),
            )
            if part not in (None, "")
        )
        hint = issue.get("hint")
        lines.append(
            f"  [{issue.get('severity')}] {issue.get('code') or ''} {location}：{issue.get('message')}"
            + (f"（提示：{hint}）" if hint else "")
        )
    return lines


# ---------------------------------------------------------------------------
# 本地配置（独立装载 ``web/api/config.py``，避免连带拉起 FastAPI 应用）
# ---------------------------------------------------------------------------


def _load_config_module() -> Any:
    path = REPO_ROOT / "web" / "api" / "config.py"
    if not path.is_file():
        raise CliError(
            f"未找到 {path}；本地直连模式需在仓库内运行，或改用 --server 远程模式",
            exit_code=EXIT_ERROR,
        )
    spec = importlib.util.spec_from_file_location("anylo_web_api_config", path)
    if spec is None or spec.loader is None:  # pragma: no cover - 路径已校验
        raise CliError(f"无法装载配置模块：{path}", exit_code=EXIT_ERROR)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("anylo_web_api_config", module)
    spec.loader.exec_module(module)
    return module


def build_local_config(args: argparse.Namespace) -> Any:
    """构建本地 ``AppConfig``（环境变量 + 命令行显式覆盖）。"""
    from dataclasses import replace

    module = _load_config_module()
    cfg = module.get_config()
    overrides: dict[str, Any] = {}
    if getattr(args, "runs_dir", None):
        overrides["runs_dir"] = Path(args.runs_dir).resolve()
    if getattr(args, "project_db", None):
        overrides["project_db"] = Path(args.project_db).resolve()
    if getattr(args, "cases_dir", None):
        overrides["cases_dir"] = Path(args.cases_dir).resolve()
    if overrides:
        cfg = replace(cfg, **overrides)
    Path(cfg.runs_dir).mkdir(parents=True, exist_ok=True)
    return cfg


# ---------------------------------------------------------------------------
# 输入装载
# ---------------------------------------------------------------------------


def _case_payload(target: str | Path) -> tuple[dict[str, Any], bytes | None]:
    """把案例目录 / ZIP 案例包转成 ``(payload, zip_bytes)``。

    目录一律打成 ZIP 案例包，保留 ``case.yaml`` 的计划期口径与 ``scenarios/`` 覆盖。
    """
    from engine.headless.client import pack_case_zip

    path = Path(target)
    if path.is_file() and path.suffix.lower() == ".zip":
        return {}, path.read_bytes()
    if path.is_dir():
        return {}, pack_case_zip(path)
    raise CliError(f"路径不存在或不是案例目录 / .zip 案例包：{path}", exit_code=EXIT_USAGE)


def _load_sweep_spec(path: str | Path) -> dict[str, Any]:
    """读取批跑规格（``.json`` 或 ``.yaml`` / ``.yml``）。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise CliError(f"批跑规格文件不存在：{file_path}", exit_code=EXIT_USAGE)
    text = file_path.read_text(encoding="utf-8")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        try:
            import yaml  # 仓库既有依赖；仅 YAML 规格时按需导入
        except ImportError as exc:  # pragma: no cover - 环境缺 PyYAML
            raise CliError(f"解析批跑规格失败（且未安装 PyYAML）：{exc}", exit_code=EXIT_ERROR) from exc
        payload = yaml.safe_load(text)
    if not isinstance(payload, Mapping):
        raise CliError("批跑规格必须是对象（project_id / scenario_id / matrix|variants ...）", exit_code=EXIT_USAGE)
    return dict(payload)


def _load_json_object(path: str | Path, *, what: str) -> dict[str, Any]:
    """读取 JSON 对象文件（假设集载荷 / 缺口评估入参）。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise CliError(f"{what}文件不存在：{file_path}", exit_code=EXIT_USAGE)
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CliError(f"{what}不是合法 JSON：{exc}", exit_code=EXIT_USAGE) from exc
    if not isinstance(payload, Mapping):
        raise CliError(f"{what}必须是 JSON 对象", exit_code=EXIT_USAGE)
    return dict(payload)


# ---------------------------------------------------------------------------
# 本地直连后端
# ---------------------------------------------------------------------------


class LocalBackend:
    """进程内直连 3.1/3.2 底座（不经 HTTP），与 API 端点共用同一套硬门禁实现。"""

    def __init__(self, cfg: Any) -> None:
        self._cfg = cfg
        self._router = importlib.import_module("web.api.routers.headless")
        self._config_module = _load_config_module()
        self._coordinator: Any = None

    # ------------------------------------------------------------------ 底座

    @property
    def cfg(self) -> Any:
        return self._cfg

    @property
    def coordinator(self) -> Any:
        if self._coordinator is None:
            from engine.headless.coordinator import HeadlessJobCoordinator

            state_db = self._config_module.resolve_headless_state_db(self._cfg)
            self._coordinator = HeadlessJobCoordinator(
                db_url_or_path=state_db,
                runs_dir=Path(self._cfg.runs_dir),
                max_concurrency=int(self._cfg.headless_max_concurrency),
                repo_root=REPO_ROOT,
            )
        return self._coordinator

    def _guard(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        """调用端点/门禁函数并把 ``HTTPException`` 归一为 :class:`CliError`。"""
        try:
            return func(*args, **kwargs)
        except CliError:
            raise
        except Exception as exc:  # noqa: BLE001 - 统一按 status_code/detail 归一
            status = getattr(exc, "status_code", None)
            if status is None:
                raise CliError(f"{type(exc).__name__}: {exc}", exit_code=EXIT_ERROR) from exc
            raise _error_from_http(int(status), getattr(exc, "detail", None)) from exc

    # ------------------------------------------------------------------ 校验

    def validate(self, target: str | Path, *, case_id: str | None = None) -> dict[str, Any]:
        payload, zip_bytes = _case_payload(target)
        if case_id:
            payload["case_id"] = case_id
        router = self._router
        work_dir = router._new_input_dir(self._cfg)
        _input_spec, report = self._guard(router._load_and_validate, payload, zip_bytes, work_dir)
        self._guard(router._enforce_zero_error, report)
        return {
            "ok": True,
            "report": router.report_payload(report),
            "input_dir": str(work_dir),
            "note": "仅校验，未写入工程库；未执行求解",
        }

    # ------------------------------------------------------------------ 单次求解

    def solve_no(
        self,
        target: str | Path,
        *,
        level: str = "L0",
        include_paths: bool = False,
        config: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
        max_threads: int | None = None,
        assumption_ledger: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        router = self._router
        payload, zip_bytes = _case_payload(target)
        payload.update({"level": level, "include_paths": include_paths})
        if config:
            payload["config"] = dict(config)
        if assumption_ledger is not None:
            payload["assumption_ledger"] = dict(assumption_ledger)
        level = self._guard(router._resolve_level, payload)
        input_spec = self._guard(router._prepare_job_input, payload, zip_bytes, self._cfg)

        job_request: dict[str, Any] = {
            "job_type": "NO_SOLVE",
            "level": level,
            "input": input_spec,
            "config": router._config_overrides(payload),
            "include_paths": include_paths,
        }
        # 4.2-3：无状态沙盘内联台账（与 /no/solve 端点共用同一编译注入实现）
        self._guard(router._apply_stateless_ledger, job_request, payload)

        row = self.coordinator.submit_job(
            job_request,
            job_type="NO_SOLVE",
            timeout_seconds=None if timeout_seconds is None else float(timeout_seconds),
            max_threads=None if max_threads is None else int(max_threads),
        )
        final = self._wait_job(str(row["job_id"]), timeout_seconds=timeout_seconds)
        body = router._result_response(final, include_tables=include_paths)
        if str(final["status"]) != "SUCCEEDED":
            raise CliError(
                f"任务终态为 {final['status']}（{final.get('error_code')}）",
                exit_code=EXIT_JOB,
                detail={"error": f"JOB_{final['status']}", **body},
            )
        return body

    # ------------------------------------------------------------------ 批跑

    def batch(self, spec: Mapping[str, Any], *, timeout_seconds: float | None = None) -> dict[str, Any]:
        router = self._router
        payload = dict(spec)
        project_id = str(payload.get("project_id") or "")
        scenario_id = str(payload.get("scenario_id") or "")
        if not project_id or not scenario_id:
            raise CliError("批跑规格需提供 project_id 与 scenario_id", exit_code=EXIT_USAGE)
        level = self._guard(router._resolve_level, payload)
        variants = self._guard(router._expand_variants, payload)
        include_paths = router._as_bool(payload.get("include_paths"))
        # P3.3 运行硬门禁（零绕过）
        self._guard(router.enforce_run_gate, self._cfg, project_id, scenario_id)
        # 4.1-2 假设集门禁 + 4.2-3 台账驱动（可选；一旦提供即强制，无绕过开关）
        assumption_set_id = str(payload.get("assumption_set_id") or "").strip()
        assumption_context: Mapping[str, Any] | None = None
        if assumption_set_id:
            assumption_context = self._guard(
                router._stateful_assumption_context,
                self._cfg,
                project_id,
                scenario_id,
                assumption_set_id,
            )
        requests = router._build_batch_requests(
            self._cfg,
            payload,
            project_id=project_id,
            scenario_id=scenario_id,
            level=level,
            variants=variants,
            include_paths=include_paths,
            assumption=assumption_context,
        )
        batch = self.coordinator.submit_batch(
            requests,
            batch_type="BATCH_SWEEP",
            timeout_seconds=None if timeout_seconds is None else float(timeout_seconds),
            max_threads=None if payload.get("max_threads") is None else int(payload["max_threads"]),
        )
        batch_id = str(batch["batch_id"])
        self._wait_batch(batch_id, timeout_seconds=timeout_seconds)
        return self._guard(router.get_batch, batch_id, coordinator=self.coordinator)

    def cancel_batch(self, batch_id: str) -> dict[str, Any]:
        return self._guard(self._router.cancel_batch, batch_id, coordinator=self.coordinator)

    # ------------------------------------------------------------------ DES 压测

    def stress_test_des(
        self,
        target: str | Path | None,
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        replications: int | None = None,
        seed: int | None = None,
        des_config: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
        max_threads: int | None = None,
    ) -> dict[str, Any]:
        router = self._router
        payload: dict[str, Any] = {}
        zip_bytes: bytes | None = None
        if target is not None:
            payload, zip_bytes = _case_payload(target)
        if replications is not None:
            payload["replications"] = replications
        if seed is not None:
            payload["seed"] = seed
        if des_config:
            payload["des_config"] = dict(des_config)
        overrides = self._guard(router._des_config_overrides, payload)
        input_spec = self._guard(
            router._prepare_job_input,
            payload,
            zip_bytes,
            self._cfg,
            project_id=str(project_id or ""),
            scenario_id=str(scenario_id or ""),
        )
        row = self.coordinator.submit_job(
            {"job_type": "DES_STRESS", "input": input_spec, "des_config": overrides},
            job_type="DES_STRESS",
            timeout_seconds=None if timeout_seconds is None else float(timeout_seconds),
            max_threads=None if max_threads is None else int(max_threads),
        )
        final = self._wait_job(str(row["job_id"]), timeout_seconds=timeout_seconds)
        body = router._result_response(final, include_tables=False)
        if str(final["status"]) != "SUCCEEDED":
            raise CliError(
                f"任务终态为 {final['status']}（{final.get('error_code')}）",
                exit_code=EXIT_JOB,
                detail={"error": f"JOB_{final['status']}", **body},
            )
        return body

    # ------------------------------------------------------------------ 4.1-2 假设台账

    def _enforce_assumption_gate(self, project_id: str, scenario_id: str, assumption_set_id: str) -> Any:
        """假设集门禁（版本哈希 + 确认状态）；未确认 / 确认后被改 → ``EXIT_GATE``。"""
        router = self._router
        try:
            decision = router.evaluate_assumption_gate(
                self._cfg.project_db, project_id, scenario_id, assumption_set_id
            )
        except KeyError as exc:
            raise CliError(
                str(exc),
                exit_code=EXIT_ERROR,
                detail={"error": "ASSUMPTION_SET_NOT_FOUND", "assumption_set_id": assumption_set_id},
            ) from exc
        self._guard(router._raise_assumption_gate, decision)
        return decision

    def assumptions_validate(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._guard(self._router.assumption_validate_body, payload)

    def assumptions_put(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str,
        scenario_id: str,
        assumption_set_id: str,
    ) -> dict[str, Any]:
        return self._guard(
            self._router.assumption_put_body,
            self._cfg,
            payload,
            project_id=project_id,
            scenario_id=scenario_id,
            assumption_set_id=assumption_set_id,
        )

    def assumptions_get(
        self, *, project_id: str, scenario_id: str, assumption_set_id: str
    ) -> dict[str, Any]:
        return self._guard(
            self._router.assumption_get_body,
            self._cfg,
            project_id=project_id,
            scenario_id=scenario_id,
            assumption_set_id=assumption_set_id,
        )

    def assumptions_confirm(
        self, *, project_id: str, scenario_id: str, assumption_set_id: str
    ) -> dict[str, Any]:
        return self._guard(
            self._router.assumption_confirm_body,
            self._cfg,
            project_id=project_id,
            scenario_id=scenario_id,
            assumption_set_id=assumption_set_id,
        )

    def assumptions_evaluate_gap(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        if assumption_set_id:
            return self._guard(
                self._router.assumption_gap_body_stateful,
                self._cfg,
                payload,
                project_id=str(project_id or ""),
                scenario_id=str(scenario_id or ""),
                assumption_set_id=assumption_set_id,
            )
        return self._guard(self._router.assumption_gap_body_stateless, payload)

    # ------------------------------------------------------------------ 4.2-3 台账编译

    def assumptions_compile(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """无状态台账编译预览（内联台账 → overlay / config + 逐条留痕；零 DB、零求解）。"""
        return self._guard(self._router.assumption_compile_body, payload)

    def assumptions_tradeoff_presets(
        self, params: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """三向经营权衡预设；给出 ``params`` 时物化数值槽位（缺参 fail-closed）。"""
        return self._guard(
            self._router.tradeoff_presets_body, {} if params is None else {"params": dict(params)}
        )

    # ------------------------------------------------------------------ 4.3 分权质询与高管简报

    def governance_executive_review(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        """分权式 AI 质询；给出 ``assumption_set_id`` 走有状态确认门禁，否则无状态沙盘（强制草稿态）。"""
        if assumption_set_id:
            return self._guard(
                self._router.executive_review_body_stateful,
                self._cfg,
                payload,
                project_id=str(project_id or ""),
                scenario_id=str(scenario_id or ""),
                assumption_set_id=assumption_set_id,
                coordinator=self.coordinator,
            )
        return self._guard(self._router.executive_review_body_stateless, payload)

    def briefs_executive(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        """高管决策简报（``payload["fmt"]`` = json / html / xlsx）。"""
        if assumption_set_id:
            return self._guard(
                self._router.executive_brief_body_stateful,
                self._cfg,
                payload,
                project_id=str(project_id or ""),
                scenario_id=str(scenario_id or ""),
                assumption_set_id=assumption_set_id,
                coordinator=self.coordinator,
            )
        return self._guard(self._router.executive_brief_body_stateless, self._cfg, payload)

    # ------------------------------------------------------------------ 4.2-2 NO → DES 桥接

    def stress_test_des_from_no(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        def _call() -> dict[str, Any]:
            status_code, body = self._router.des_from_no_submit(
                self._cfg,
                payload,
                coordinator=self.coordinator,
                notifier=None,
                wait=True,
            )
            if status_code != 200:
                raise CliError(
                    str(body.get("error") or "DES 压测任务未成功结束"),
                    exit_code=EXIT_JOB,
                    detail=body,
                )
            return body

        return self._guard(_call)

    def assumptions_evaluate_gap_from_jobs(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        if assumption_set_id:
            return self._guard(
                self._router.assumption_gap_from_jobs_body_stateful,
                self._cfg,
                payload,
                project_id=str(project_id or ""),
                scenario_id=str(scenario_id or ""),
                assumption_set_id=assumption_set_id,
                coordinator=self.coordinator,
            )
        return self._guard(
            self._router.assumption_gap_from_jobs_body_stateless,
            payload,
            coordinator=self.coordinator,
        )

    # ------------------------------------------------------------------ 4.2-1 GFA 一键入口

    def gfa_apply(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str,
        scenario_id: str,
    ) -> dict[str, Any]:
        return self._guard(
            self._router.gfa_apply_body,
            self._cfg,
            payload,
            project_id=project_id,
            scenario_id=scenario_id,
        )

    # ------------------------------------------------------------------ 任务管理

    def job_status(self, job_id: str) -> dict[str, Any]:
        return self._guard(self._router.get_job, job_id, coordinator=self.coordinator)

    def job_cancel(self, job_id: str) -> dict[str, Any]:
        return self._guard(self._router.cancel_job, job_id, coordinator=self.coordinator)

    def job_manifest(self, job_id: str) -> dict[str, Any]:
        response = self._guard(self._router.get_manifest, job_id, coordinator=self.coordinator)
        text = getattr(response, "body", b"")
        return json.loads(text.decode("utf-8") if isinstance(text, bytes) else str(text))

    def job_result(self, job_id: str, *, include_tables: bool = False) -> dict[str, Any]:
        return self._guard(
            self._router.get_result, job_id, include_tables=include_tables, coordinator=self.coordinator
        )

    # ------------------------------------------------------------------ 等待

    def _wait_job(self, job_id: str, *, timeout_seconds: float | None = None) -> dict[str, Any]:
        wait = float(timeout_seconds) + 60.0 if timeout_seconds else 3600.0
        try:
            return self.coordinator.wait_for(job_id, timeout_seconds=wait)
        except TimeoutError as exc:
            raise CliError(str(exc), exit_code=EXIT_JOB) from exc

    def _wait_batch(self, batch_id: str, *, timeout_seconds: float | None = None) -> None:
        terminal = set(self._router.HEADLESS_TERMINAL_STATUSES)
        deadline = time.monotonic() + (float(timeout_seconds) + 120.0 if timeout_seconds else 7200.0)
        while True:
            self.coordinator.poll()
            jobs = self.coordinator.list_jobs(batch_id=batch_id)
            if jobs and all(str(job["status"]) in terminal for job in jobs):
                return
            if time.monotonic() >= deadline:
                raise CliError(f"批次 {batch_id} 未在限定时间内全部终态", exit_code=EXIT_JOB)
            time.sleep(0.2)


# ---------------------------------------------------------------------------
# 远程服务后端（3.3 SDK）
# ---------------------------------------------------------------------------


class RemoteBackend:
    """通过 3.3 SDK 调用运行中的 Headless Server。"""

    def __init__(self, base_url: str, *, token: str | None = None, timeout: float = 3600.0) -> None:
        from engine.headless.client import AnyloHeadlessClient

        self._client = AnyloHeadlessClient(base_url, token=token, timeout=timeout)

    def _guard(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except CliError:
            raise
        except Exception as exc:  # noqa: BLE001 - SDK 异常统一归一
            raise _error_from_sdk(exc) from exc

    def validate(self, target: str | Path, *, case_id: str | None = None) -> dict[str, Any]:
        return self._guard(self._client.validate, case_path=target, case_id=case_id)

    def solve_no(
        self,
        target: str | Path,
        *,
        level: str = "L0",
        include_paths: bool = False,
        config: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
        max_threads: int | None = None,
        assumption_ledger: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._guard(
            self._client.solve_no,
            case_path=target,
            level=level,
            include_paths=include_paths,
            config=config,
            assumption_ledger=assumption_ledger,
            sync=True,
            timeout_seconds=timeout_seconds,
            max_threads=max_threads,
        )

    def batch(self, spec: Mapping[str, Any], *, timeout_seconds: float | None = None) -> dict[str, Any]:
        payload = dict(spec)
        project_id = str(payload.pop("project_id", "") or "")
        scenario_id = str(payload.pop("scenario_id", "") or "")
        if not project_id or not scenario_id:
            raise CliError("批跑规格需提供 project_id 与 scenario_id", exit_code=EXIT_USAGE)
        created = self._guard(
            self._client.create_batch,
            project_id=project_id,
            scenario_id=scenario_id,
            level=str(payload.get("level") or "L0"),
            config=payload.get("config"),
            variants=payload.get("variants"),
            matrix=payload.get("matrix"),
            include_paths=bool(payload.get("include_paths")),
            timeout_seconds=timeout_seconds,
            max_threads=payload.get("max_threads"),
            assumption_set_id=payload.get("assumption_set_id"),
        )
        return self._guard(self._client.wait_batch, str(created["batch_id"]))

    def cancel_batch(self, batch_id: str) -> dict[str, Any]:
        return self._guard(self._client.cancel_batch, batch_id)

    def stress_test_des(
        self,
        target: str | Path | None,
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        replications: int | None = None,
        seed: int | None = None,
        des_config: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
        max_threads: int | None = None,
    ) -> dict[str, Any]:
        if target is None and not (project_id and scenario_id):
            raise CliError("需提供案例路径，或同时提供 --project-id 与 --scenario-id", exit_code=EXIT_USAGE)
        return self._guard(
            self._client.stress_test_des,
            case_path=target,
            project_id=project_id,
            scenario_id=scenario_id,
            replications=replications,
            seed=seed,
            des_config=des_config,
            sync=True,
            timeout_seconds=timeout_seconds,
            max_threads=max_threads,
        )

    def stress_test_des_from_no(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._guard(
            self._client.stress_test_des_from_no,
            str(payload.get("no_job_id") or ""),
            iteration=payload.get("iteration"),
            replications=payload.get("replications"),
            seed=payload.get("seed"),
            des_config=payload.get("des_config"),
            dry_run=bool(payload.get("dry_run")),
            sync=True,
            timeout_seconds=payload.get("timeout_seconds"),
            max_threads=payload.get("max_threads"),
        )

    # ------------------------------------------------------------------ 4.1-2 假设台账

    def assumptions_validate(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._guard(self._client.validate_assumption_set, payload)

    def assumptions_put(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str,
        scenario_id: str,
        assumption_set_id: str,
    ) -> dict[str, Any]:
        return self._guard(
            self._client.put_assumption_set,
            assumption_set_id,
            payload,
            project_id=project_id,
            scenario_id=scenario_id,
        )

    def assumptions_get(
        self, *, project_id: str, scenario_id: str, assumption_set_id: str
    ) -> dict[str, Any]:
        return self._guard(
            self._client.get_assumption_set,
            assumption_set_id,
            project_id=project_id,
            scenario_id=scenario_id,
        )

    def assumptions_confirm(
        self, *, project_id: str, scenario_id: str, assumption_set_id: str
    ) -> dict[str, Any]:
        return self._guard(
            self._client.confirm_assumption_set,
            assumption_set_id,
            project_id=project_id,
            scenario_id=scenario_id,
        )

    def assumptions_evaluate_gap(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        return self._guard(
            self._client.evaluate_financial_gap,
            payload,
            project_id=project_id,
            scenario_id=scenario_id,
            assumption_set_id=assumption_set_id,
        )

    def assumptions_evaluate_gap_from_jobs(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        return self._guard(
            self._client.evaluate_financial_gap_from_jobs,
            payload,
            project_id=project_id,
            scenario_id=scenario_id,
            assumption_set_id=assumption_set_id,
        )

    # ------------------------------------------------------------------ 4.2-3 台账编译

    def assumptions_compile(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._guard(self._client.compile_assumption_set, payload)

    def assumptions_tradeoff_presets(
        self, params: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        return self._guard(self._client.get_tradeoff_presets, params)

    # ------------------------------------------------------------------ 4.3 分权质询与高管简报

    def governance_executive_review(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        return self._guard(
            self._client.executive_governance_review,
            payload,
            project_id=project_id,
            scenario_id=scenario_id,
            assumption_set_id=assumption_set_id,
        )

    def briefs_executive(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        scenario_id: str | None = None,
        assumption_set_id: str | None = None,
    ) -> dict[str, Any]:
        return self._guard(
            self._client.export_executive_brief,
            payload,
            project_id=project_id,
            scenario_id=scenario_id,
            assumption_set_id=assumption_set_id,
        )

    # ------------------------------------------------------------------ 4.2-1 GFA 一键入口

    def gfa_apply(
        self,
        payload: Mapping[str, Any],
        *,
        project_id: str,
        scenario_id: str,
    ) -> dict[str, Any]:
        return self._guard(
            self._client.apply_gfa,
            payload,
            project_id=project_id,
            scenario_id=scenario_id,
            dry_run=bool(payload.get("dry_run")),
        )

    def job_status(self, job_id: str) -> dict[str, Any]:
        return self._guard(self._client.get_job, job_id)

    def job_cancel(self, job_id: str) -> dict[str, Any]:
        return self._guard(self._client.cancel_job, job_id)

    def job_manifest(self, job_id: str) -> dict[str, Any]:
        return self._guard(self._client.get_manifest, job_id)

    def job_result(self, job_id: str, *, include_tables: bool = False) -> dict[str, Any]:
        return self._guard(self._client.get_result, job_id, include_tables=include_tables)


def build_backend(args: argparse.Namespace) -> Any:
    """按 ``--server`` / ``ANYLO_SERVER_URL`` 选择远程或本地后端。"""
    server = getattr(args, "server", None) or os.environ.get("ANYLO_SERVER_URL")
    if server:
        token = getattr(args, "token", None) or os.environ.get("ANYLO_API_TOKEN")
        return RemoteBackend(server, token=token)
    return LocalBackend(build_local_config(args))


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def _write_tables(out_dir: Path, tables: Mapping[str, Any]) -> list[Path]:
    import pandas as pd

    written: list[Path] = []
    for name, rows in tables.items():
        target = out_dir / str(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_csv(target, index=False, encoding="utf-8")
        written.append(target)
    return written


def _persist(out_dir: str | None, body: Mapping[str, Any], backend: Any) -> list[str]:
    """把结果 / 清单 / 结果表落盘到 ``--out-dir``，返回相对路径列表。"""
    if not out_dir:
        return []
    root = Path(out_dir)
    written: list[str] = []
    if body.get("job"):
        job_id = str(body["job"].get("job_id") or "")
        _write_json(root / "job.json", body["job"])
        written.append("job.json")
        if job_id:
            try:
                manifest = backend.job_manifest(job_id)
            except CliError:
                manifest = None
            if manifest:
                _write_json(root / "run_manifest.json", manifest)
                written.append("run_manifest.json")
    if body.get("result") is not None:
        _write_json(root / "result.json", body["result"])
        written.append("result.json")
    if body.get("manifest_summary") is not None:
        _write_json(root / "manifest_summary.json", body["manifest_summary"])
        written.append("manifest_summary.json")
    if isinstance(body.get("tables"), Mapping):
        for path in _write_tables(root, body["tables"]):
            written.append(str(path.relative_to(root)).replace("\\", "/"))
    if body.get("batch") is not None or body.get("comparison") is not None:
        _write_json(root / "batch.json", body)
        written.append("batch.json")
        comparison = body.get("comparison")
        if isinstance(comparison, list) and comparison:
            import pandas as pd

            frame = pd.json_normalize(comparison)
            frame.to_csv(root / "comparison.csv", index=False, encoding="utf-8")
            written.append("comparison.csv")
    return written


def _emit(payload: Mapping[str, Any], *, as_json: bool, lines: Sequence[str]) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return
    for line in lines:
        print(line)


def _summarize_solve(body: Mapping[str, Any]) -> list[str]:
    result = body.get("result") or {}
    summary = result.get("summary") or {}
    service = summary.get("service") or {}
    lines = [
        f"[anylo] job={body.get('job', {}).get('job_id')} status={body.get('job', {}).get('status')}"
        f" solve_status={result.get('solve_status')} objective_total={result.get('objective_total')}",
        f"[anylo] service_level={service.get('service_level')} unmet_qty={service.get('unmet_qty')}"
        f" kpi_publishable={result.get('kpi_publishable')}",
    ]
    if summary.get("paths"):
        lines.append(f"[anylo] 全路径 4 视图行数：{summary['paths']}")
    if summary.get("iis"):
        lines.append(f"[anylo] 不可行 IIS：约束 {len(summary['iis'].get('constraints') or [])} 条")
    return lines


def _summarize_des(body: Mapping[str, Any]) -> list[str]:
    result = body.get("result") or {}
    summary = result.get("summary") or {}
    return [
        f"[anylo] job={body.get('job', {}).get('job_id')} status={body.get('job', {}).get('status')}"
        f" solve_status={result.get('solve_status')}",
        f"[anylo] OTIF 置信带：{summary.get('otif_band')}",
        f"[anylo] TTR 分布：{summary.get('ttr_band')}",
    ]


def _summarize_batch(body: Mapping[str, Any]) -> list[str]:
    progress = body.get("progress") or {}
    pareto = body.get("pareto") or {}
    lines = [
        f"[anylo] batch={body.get('batch', {}).get('batch_id')} status={body.get('batch', {}).get('status')}"
        f" progress={progress.get('by_status')}",
        f"[anylo] 帕累托推荐：{pareto.get('recommended_job_id')}",
    ]
    for row in body.get("comparison") or ():
        lines.append(
            f"  - {row.get('job_id')} variant={row.get('variant')} objective={row.get('objective_total')}"
            f" service={row.get('service_level')} pareto={row.get('pareto_front')}"
            f" recommended={row.get('recommended')}"
        )
    return lines


# ---------------------------------------------------------------------------
# 子命令
# ---------------------------------------------------------------------------


def _cmd_validate(args: argparse.Namespace, backend: Any) -> int:
    body = backend.validate(args.path, case_id=args.case_id)
    report = body.get("report") or {}
    counts = report.get("counts") or {}
    written = _persist(args.out_dir, body, backend)
    _emit(
        body,
        as_json=args.json,
        lines=[
            f"[anylo] 校验通过：ERROR={counts.get('ERROR', 0)} WARNING={counts.get('WARNING', 0)}"
            f"（{args.path}）",
            *[f"[anylo] 已写出：{item}" for item in written],
        ],
    )
    return EXIT_OK


def _cmd_solve_no(args: argparse.Namespace, backend: Any) -> int:
    config = json.loads(args.config) if args.config else None
    ledger = _load_json_object(args.assumption_ledger, what="内联假设台账") if args.assumption_ledger else None
    body = backend.solve_no(
        args.path,
        level=args.level,
        include_paths=args.include_paths,
        config=config,
        timeout_seconds=args.timeout_seconds,
        max_threads=args.max_threads,
        assumption_ledger=ledger,
    )
    written = _persist(args.out_dir, body, backend)
    lines = [*_summarize_solve(body)]
    result = body.get("result") or {}
    if result.get("assumption_set_id"):
        lines.append(
            f"[anylo] 台账驱动（无状态沙盘）：set={result.get('assumption_set_id')}"
            f" version_hash={result.get('assumption_version_hash')}"
            f" confirmed={result.get('assumption_set_confirmed')}"
            f" applied={len(result.get('applied_assumptions') or ())}"
        )
    lines.extend(f"[anylo] 已写出：{item}" for item in written)
    _emit(body, as_json=args.json, lines=lines)
    return EXIT_OK


def _cmd_batch(args: argparse.Namespace, backend: Any) -> int:
    spec = _load_sweep_spec(args.sweep)
    body = backend.batch(spec, timeout_seconds=args.timeout_seconds)
    written = _persist(args.out_dir, body, backend)
    _emit(body, as_json=args.json, lines=[*_summarize_batch(body), *[f"[anylo] 已写出：{i}" for i in written]])
    return EXIT_OK


def _cmd_stress_des(args: argparse.Namespace, backend: Any) -> int:
    des_config = json.loads(args.des_config) if args.des_config else None
    body = backend.stress_test_des(
        args.target,
        project_id=args.project_id,
        scenario_id=args.scenario_id,
        replications=args.replications,
        seed=args.seed,
        des_config=des_config,
        timeout_seconds=args.timeout_seconds,
        max_threads=args.max_threads,
    )
    written = _persist(args.out_dir, body, backend)
    _emit(body, as_json=args.json, lines=[*_summarize_des(body), *[f"[anylo] 已写出：{i}" for i in written]])
    return EXIT_OK


def _cmd_stress_des_from_no(args: argparse.Namespace, backend: Any) -> int:
    payload: dict[str, Any] = {"no_job_id": args.no_job_id}
    if args.iteration is not None:
        payload["iteration"] = args.iteration
    if args.replications is not None:
        payload["replications"] = args.replications
    if args.seed is not None:
        payload["seed"] = args.seed
    if args.des_config:
        payload["des_config"] = json.loads(args.des_config)
    if args.dry_run:
        payload["dry_run"] = True
    if args.timeout_seconds is not None:
        payload["timeout_seconds"] = args.timeout_seconds
    if args.max_threads is not None:
        payload["max_threads"] = args.max_threads

    body = backend.stress_test_des_from_no(payload)
    if body.get("dry_run"):
        validation = body.get("validation") or {}
        overlay = body.get("overlay") or {}
        lines = [
            f"[anylo] des from-no dry_run：no_job={body.get('no_job_id')} iteration={body.get('iteration')}",
            f"  站点 保留={len(validation.get('sites_kept') or ())}"
            f" 剔除={len(validation.get('sites_excluded') or ())} 状态来源={overlay.get('state_source')}",
        ]
        for step in body.get("next_steps") or ():
            lines.append(f"  下一步：{step}")
        _emit(body, as_json=args.json, lines=lines)
        return EXIT_OK

    written = _persist(args.out_dir, body, backend)
    lines = [*_summarize_des(body)]
    overlay = ((body.get("result") or {}).get("summary") or {}).get("des_overlay") or {}
    if overlay:
        validation = overlay.get("validation") or {}
        lines.append(
            f"[anylo] NO→DES overlay：保留站点={validation.get('sites_kept')}"
            f" 剔除站点={validation.get('sites_excluded')}"
        )
    lines.extend(f"[anylo] 已写出：{item}" for item in written)
    _emit(body, as_json=args.json, lines=lines)
    return EXIT_OK


def _cmd_assumptions(args: argparse.Namespace, backend: Any) -> int:
    action = args.action
    payload = _load_json_object(args.payload, what="假设集 / 缺口评估入参") if args.payload else {}

    if action == "validate":
        body = backend.assumptions_validate(payload)
        report = body.get("report") or {}
        counts = report.get("counts") or {}
        lines = [
            f"[anylo] 假设集校验通过：ERROR={counts.get('ERROR', 0)} WARNING={counts.get('WARNING', 0)}"
            f" version_hash={body.get('version_hash')}"
            f" assumption_set_confirmed={body.get('assumption_set_confirmed')}"
        ]
    elif action == "compile":
        body = backend.assumptions_compile(payload)
        lines = [
            f"[anylo] 台账编译预览（无状态）：set={body.get('assumption_set_id')}"
            f" version_hash={body.get('assumption_version_hash')}"
            f" assumption_set_confirmed={body.get('assumption_set_confirmed')}"
        ]
        for field, value in (body.get("variant") or {}).items():
            lines.append(f"  · overlay {field}={value}")
        for field, value in (body.get("config") or {}).items():
            lines.append(f"  · config {field}={value}")
        for item in body.get("applied_assumptions") or ():
            lines.append(
                f"  - {item.get('assumption_type')}/{item.get('scope')}/{item.get('target_id')}"
                f" → {item.get('field')}={item.get('value')}（{item.get('effect')}）"
            )
        for item in body.get("merge_conflicts") or ():
            lines.append(
                f"  ! 冲突 {item.get('channel')}.{item.get('field')}：台账={item.get('ledger_value')}"
                f" 覆盖方={item.get('override_value')} 胜出={item.get('winner')}"
            )
    elif action == "tradeoff-presets":
        params = payload.get("params") if isinstance(payload.get("params"), Mapping) else (
            payload if payload else None
        )
        body = backend.assumptions_tradeoff_presets(params)
        lines = [f"[anylo] 三向经营权衡预设：materialized={body.get('presets') and body['presets'][0].get('materialized')}"]
        for item in body.get("presets") or ():
            lines.append(
                f"  - {item.get('preset_id')}（{item.get('label')}）config={item.get('config')}"
                f" 必填={item.get('required_params')} 待填={item.get('pending_params')}"
            )
    elif action in {"put", "get", "confirm"}:
        if not (args.project_id and args.scenario_id and args.assumption_set_id):
            raise CliError(
                f"assumptions {action} 需同时提供 --project-id / --scenario-id / --assumption-set-id",
                exit_code=EXIT_USAGE,
            )
        scope = {
            "project_id": args.project_id,
            "scenario_id": args.scenario_id,
            "assumption_set_id": args.assumption_set_id,
        }
        if action == "put":
            body = backend.assumptions_put(payload, **scope)
        elif action == "get":
            body = backend.assumptions_get(**scope)
        else:
            body = backend.assumptions_confirm(**scope)
        gate = body.get("gate") or {}
        lines = [
            f"[anylo] assumptions {action}：{args.assumption_set_id}"
            f" passed={gate.get('passed')} reason={gate.get('reason_code')}"
            f" version_hash={gate.get('version_hash')}"
        ]
    else:  # evaluate-gap / evaluate-gap-from-jobs
        if args.assumption_set_id and not (args.project_id and args.scenario_id):
            raise CliError(
                "有状态缺口评估需同时提供 --project-id / --scenario-id / --assumption-set-id",
                exit_code=EXIT_USAGE,
            )
        runner = (
            backend.assumptions_evaluate_gap_from_jobs
            if action == "evaluate-gap-from-jobs"
            else backend.assumptions_evaluate_gap
        )
        body = runner(
            payload,
            project_id=args.project_id,
            scenario_id=args.scenario_id,
            assumption_set_id=args.assumption_set_id,
        )
        lines = [
            f"[anylo] 缺口评估：assumption_set_confirmed={body.get('assumption_set_confirmed')}"
            f" baseline={body.get('baseline_plan_id')}"
        ]
        for source in body.get("plan_sources") or ():
            lines.append(
                f"  · 方案来源 plan={source.get('plan_id')} no_job={source.get('no_job_id')}"
                f" iteration={source.get('iteration')} des_job={source.get('des_job_id')}"
            )
        for card in body.get("cards") or ():
            lines.append(
                f"  - {card.get('plan_id')} status={card.get('business_status')}"
                f" gap_publishable={card.get('gap_publishable')}"
                f" kpi_publishable={card.get('kpi_publishable')}"
                f" reason={card.get('gap_gate_reason')}"
            )

    _emit(body, as_json=args.json, lines=lines)
    return EXIT_OK


def _cmd_governance(args: argparse.Namespace, backend: Any) -> int:
    """4.3 分权式 AI 质询（只读计算型：仅强制质询，无商业决策硬否决权）。"""
    payload = _load_json_object(args.payload, what="高管质询入参") if args.payload else {}
    if args.assumption_set_id and not (args.project_id and args.scenario_id):
        raise CliError(
            "有状态高管质询需同时提供 --project-id / --scenario-id / --assumption-set-id",
            exit_code=EXIT_USAGE,
        )
    body = backend.governance_executive_review(
        payload,
        project_id=args.project_id,
        scenario_id=args.scenario_id,
        assumption_set_id=args.assumption_set_id,
    )
    gate = body.get("gate_summary") or {}
    lines = [
        f"[anylo] 分权式 AI 质询：gate_status={gate.get('gate_status')}"
        f" draft={body.get('draft')}"
        f" assumption_set_confirmed={body.get('assumption_set_confirmed')}"
    ]
    if body.get("version_hash"):
        lines.append(f"  · 假设版本哈希={body['version_hash']}")
    for item in body.get("compliance_checks") or ():
        lines.append(
            f"  - 合规 {item.get('rule_id')} status={item.get('status')}"
            f" 必答={item.get('mandatory_challenge')}：{item.get('observed_value_text')}"
        )
    for item in body.get("premise_challenges") or ():
        lines.append(
            f"  ! 前提挑战 {item.get('challenge_id')}（{item.get('severity')}）"
            f" {item.get('title')}：{item.get('question_for_owner')}"
        )
    for item in body.get("anomaly_findings") or ():
        lines.append(
            f"  · 异常 {item.get('anomaly_id')}（{item.get('severity')}）"
            f" {item.get('title')}：{item.get('impact_summary')}"
        )
    for item in body.get("mandatory_challenges") or ():
        lines.append(f"  ? 必答质询 {item.get('challenge_id')}（来源 {item.get('source_role')}）")
    _emit(body, as_json=args.json, lines=lines)
    return EXIT_OK


def _cmd_briefs(args: argparse.Namespace, backend: Any) -> int:
    """4.3 高管决策简报（json / html / xlsx）。"""
    payload = _load_json_object(args.payload, what="高管简报入参") if args.payload else {}
    if args.fmt:
        payload["fmt"] = args.fmt
    if args.assumption_set_id and not (args.project_id and args.scenario_id):
        raise CliError(
            "有状态高管简报需同时提供 --project-id / --scenario-id / --assumption-set-id",
            exit_code=EXIT_USAGE,
        )
    body = backend.briefs_executive(
        payload,
        project_id=args.project_id,
        scenario_id=args.scenario_id,
        assumption_set_id=args.assumption_set_id,
    )
    brief = body.get("brief") or {}
    lines = [
        f"[anylo] 高管决策简报：fmt={body.get('fmt')} draft={body.get('draft')}"
        f" assumption_set_confirmed={body.get('assumption_set_confirmed')}"
    ]
    if body.get("version_hash"):
        lines.append(f"  · 假设版本哈希={body['version_hash']}")
    gates = brief.get("dual_gates") or {}
    lines.append(f"  · KPI 门禁：{(gates.get('kpi') or {}).get('headline')}")
    lines.append(f"  · 经营缺口门禁：{(gates.get('gap') or {}).get('headline')}")
    for card in brief.get("plan_cards") or ():
        card_gates = card.get("gates") or {}
        lines.append(
            f"  - {card.get('plan_id')} kpi={(card_gates.get('kpi') or {}).get('badge')}"
            f" gap={(card_gates.get('gap') or {}).get('badge')}"
        )
    recommendation = brief.get("recommendation") or {}
    if recommendation:
        lines.append(
            f"  → 建议方案：{recommendation.get('recommended_plan_id') or '无'}"
            f"（{recommendation.get('basis')}）"
        )
    for artifact in body.get("artifacts") or ():
        lines.append(f"  · 产物 {artifact.get('format')}：{artifact.get('path')}")
    _emit(body, as_json=args.json, lines=lines)
    return EXIT_OK


def _cmd_gfa(args: argparse.Namespace, backend: Any) -> int:
    payload = _load_json_object(args.payload, what="GFA 入参") if args.payload else {}
    if args.dry_run:
        payload["dry_run"] = True
    if args.routing_mode:
        gfa_cfg = dict(payload.get("gfa") or {})
        gfa_cfg["routing_mode"] = args.routing_mode
        payload["gfa"] = gfa_cfg
    if args.site_timezone:
        payload["site_timezone"] = args.site_timezone

    body = backend.gfa_apply(payload, project_id=args.project_id, scenario_id=args.scenario_id)
    plan = body.get("plan") or {}
    lane_gap = body.get("lane_gap") or {}
    degradation_warning = body.get("degradation_warning") or (body.get("gfa") or {}).get(
        "degradation_warning"
    )
    if degradation_warning:
        # 自动回退到球面近似：显式告警到 stderr（绝不静默降级）
        print(
            f"[anylo] 路网降级告警：{degradation_warning}（当前结果为球面近似降级结果）",
            file=sys.stderr,
        )
    lines = [
        f"[anylo] gfa apply：applied={body.get('applied')} dry_run={body.get('dry_run')}"
        f" 新增候选站点={plan.get('new_site_count')} 选址属性={plan.get('new_facility_option_count')}"
        f" routing={((body.get('gfa') or {}).get('routing_provider'))}",
        f"  跳过已登记：sites={len(plan.get('skipped_site_ids') or ())}"
        f" site_facility_options={len(plan.get('skipped_facility_option_site_ids') or ())}",
    ]
    for note in plan.get("notes") or ():
        lines.append(f"  · {note}")
    if not lane_gap.get("lanes_complete", True):
        # 车道缺失：显式报错到 stderr（绝不自动生成车道）
        print(f"[anylo] {lane_gap.get('message')}", file=sys.stderr)
        for item in lane_gap.get("missing_lanes") or ():
            lines.append(
                f"  待补车道 {item.get('origin_site_id')} -> {item.get('dest_site_id')}"
                f"（参考 {item.get('reference_distance_km')} km / {item.get('reference_transit_hours')} h）"
            )
    for step in body.get("next_steps") or ():
        lines.append(f"  下一步：{step}")
    _emit(body, as_json=args.json, lines=lines)
    return EXIT_OK


def _cmd_job(args: argparse.Namespace, backend: Any) -> int:
    action = args.action
    if action == "status":
        body = backend.job_status(args.job_id)
        job = body.get("job") or {}
        _emit(
            body,
            as_json=args.json,
            lines=[f"[anylo] job={job.get('job_id')} status={job.get('status')} error={job.get('error_code')}"],
        )
    elif action == "cancel":
        body = backend.job_cancel(args.job_id)
        job = body.get("job") or {}
        _emit(
            body,
            as_json=args.json,
            lines=[f"[anylo] job={job.get('job_id')} status={job.get('status')} cancelled={body.get('cancelled')}"],
        )
    elif action == "manifest":
        body = backend.job_manifest(args.job_id)
        _emit(
            body,
            as_json=args.json,
            lines=[
                f"[anylo] manifest job={body.get('job_id')} status={body.get('job_status')}"
                f" output_sha256={body.get('output_sha256')}"
            ],
        )
    else:  # result
        body = backend.job_result(args.job_id, include_tables=args.include_paths)
        _emit(body, as_json=args.json, lines=_summarize_solve(body))
    return EXIT_OK


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------


def _common_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--server", help="远程 Headless Server 地址（默认读 ANYLO_SERVER_URL）")
    parser.add_argument("--token", help="Bearer 令牌（默认读 ANYLO_API_TOKEN）")
    parser.add_argument("--runs-dir", help="本地模式作业目录（默认读 ANYLO_RUNS_DIR）")
    parser.add_argument("--project-db", help="本地模式工程库（默认读 ANYLO_PROJECT_DB）")
    parser.add_argument("--cases-dir", help="本地模式案例库（默认读 ANYLO_CASES_DIR）")
    parser.add_argument("--out-dir", help="把结果 / 清单 / 结果表写入该目录")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    return parser


def build_parser() -> argparse.ArgumentParser:
    common = _common_parser()
    parser = argparse.ArgumentParser(
        prog="anylo",
        description="Anylo Headless CLI：无状态校验 / NO 求解 / 情景批跑 / DES 压测 / 任务管理"
        "（通用选项写在子命令之后，如 ``anylo validate case --json``）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_validate = sub.add_parser("validate", parents=[common], help="校验案例目录或 ZIP 案例包")
    p_validate.add_argument("path", help="案例目录或 .zip 案例包")
    p_validate.add_argument("--case-id", help="覆盖案例 ID")
    p_validate.set_defaults(func=_cmd_validate)

    p_solve = sub.add_parser("solve", help="单次 NO 求解")
    solve_sub = p_solve.add_subparsers(dest="solve_command", required=True)
    p_solve_no = solve_sub.add_parser("no", parents=[common], help="NO-L0~L3 优化")
    p_solve_no.add_argument("path", help="案例目录或 .zip 案例包")
    p_solve_no.add_argument("--level", default="L0", choices=["L0", "L1", "L2", "L3"])
    p_solve_no.add_argument("--include-paths", action="store_true", help="输出全路径 4 视图")
    p_solve_no.add_argument("--config", help="NO 配置覆盖（JSON 字符串）")
    p_solve_no.add_argument(
        "--assumption-ledger",
        help="4.2-3 内联假设台账 JSON 文件（无状态沙盘；不要求入库确认）",
    )
    p_solve_no.add_argument("--timeout-seconds", type=float)
    p_solve_no.add_argument("--max-threads", type=int)
    p_solve_no.set_defaults(func=_cmd_solve_no)

    p_batch = sub.add_parser("batch", parents=[common], help="情景参数矩阵批跑 + 帕累托推荐")
    p_batch.add_argument("sweep", help="批跑规格（.json / .yaml）")
    p_batch.add_argument("--timeout-seconds", type=float)
    p_batch.set_defaults(func=_cmd_batch)

    p_stress = sub.add_parser("stress-test", help="DES 多 Replication 随机压测")
    stress_sub = p_stress.add_subparsers(dest="stress_command", required=True)
    p_stress_des = stress_sub.add_parser("des", parents=[common], help="DES 压测")
    p_stress_des.add_argument("target", nargs="?", help="案例目录或 .zip 案例包（有状态模式可省略）")
    p_stress_des.add_argument("--project-id")
    p_stress_des.add_argument("--scenario-id")
    p_stress_des.add_argument("--replications", type=int)
    p_stress_des.add_argument("--seed", type=int)
    p_stress_des.add_argument("--des-config", help="DesConfig 覆盖（JSON 字符串）")
    p_stress_des.add_argument("--timeout-seconds", type=float)
    p_stress_des.add_argument("--max-threads", type=int)
    p_stress_des.set_defaults(func=_cmd_stress_des)
    p_stress_from_no = stress_sub.add_parser(
        "from-no", parents=[common], help="对已解 NO 方案一键 DES 压测（NO→DES 显式 overlay）"
    )
    p_stress_from_no.add_argument("no_job_id", help="已解 NO_SOLVE 任务 ID")
    p_stress_from_no.add_argument("--iteration", type=int, help="NO 解池候选 iteration（缺省用最优解）")
    p_stress_from_no.add_argument("--replications", type=int)
    p_stress_from_no.add_argument("--seed", type=int)
    p_stress_from_no.add_argument("--des-config", help="DesConfig 覆盖（JSON 字符串）")
    p_stress_from_no.add_argument("--dry-run", action="store_true", help="只输出 overlay 与网络校验结果")
    p_stress_from_no.add_argument("--timeout-seconds", type=float)
    p_stress_from_no.add_argument("--max-threads", type=int)
    p_stress_from_no.set_defaults(func=_cmd_stress_des_from_no)

    p_assumptions = sub.add_parser("assumptions", help="商业假设台账 / AOP 目标 / 缺口评估（4.1-2 / 4.2-3）")
    assumptions_sub = p_assumptions.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("validate", "无状态沙盘校验假设集载荷（不写库、不要求确认）"),
        ("put", "整集覆盖写入假设集（需 --project-id / --scenario-id / --assumption-set-id）"),
        ("get", "读取假设集 + 版本哈希 + 门禁判定"),
        ("confirm", "确认假设集当前版本"),
        ("evaluate-gap", "AOP 缺口评估（给出 --assumption-set-id 时走有状态门禁）"),
        (
            "evaluate-gap-from-jobs",
            "AOP 缺口评估（方案 = 已解 NO job / 附带 DES job；给出 --assumption-set-id 走有状态门禁）",
        ),
        ("compile", "4.2-3 无状态台账编译预览（台账 → overlay / config + 逐条留痕）"),
        ("tradeoff-presets", "4.2-3 三向经营权衡预设（利润 / 现金流 / 交付韧性优先）"),
    ):
        p_action = assumptions_sub.add_parser(action, parents=[common], help=help_text)
        p_action.add_argument("--payload", help="假设集 / 缺口评估入参 JSON 文件")
        p_action.add_argument("--project-id")
        p_action.add_argument("--scenario-id")
        p_action.add_argument("--assumption-set-id")
        p_action.set_defaults(func=_cmd_assumptions)

    p_governance = sub.add_parser("governance", help="分权式 AI 质询（4.3，只读计算型）")
    governance_sub = p_governance.add_subparsers(dest="action", required=True)
    p_exec_review = governance_sub.add_parser(
        "executive-review",
        parents=[common],
        help="高管分权质询（给出 --assumption-set-id 走有状态确认门禁；缺省为无状态沙盘草稿态）",
    )
    p_exec_review.add_argument("--payload", help="质询入参 JSON 文件（gap_report / plans / plan_evidence）")
    p_exec_review.add_argument("--project-id")
    p_exec_review.add_argument("--scenario-id")
    p_exec_review.add_argument("--assumption-set-id")
    p_exec_review.set_defaults(func=_cmd_governance)

    p_briefs = sub.add_parser("briefs", help="高管决策简报（4.3）")
    briefs_sub = p_briefs.add_subparsers(dest="action", required=True)
    p_exec_brief = briefs_sub.add_parser(
        "executive",
        parents=[common],
        help="高管决策简报导出（--fmt json|html|xlsx；给出 --assumption-set-id 走有状态确认门禁）",
    )
    p_exec_brief.add_argument("--payload", help="简报入参 JSON 文件（gap_report / plans / plan_evidence / title）")
    p_exec_brief.add_argument("--fmt", choices=["json", "html", "xlsx"], help="导出格式（缺省 json）")
    p_exec_brief.add_argument("--project-id")
    p_exec_brief.add_argument("--scenario-id")
    p_exec_brief.add_argument("--assumption-set-id")
    p_exec_brief.set_defaults(func=_cmd_briefs)

    p_gfa = sub.add_parser("gfa", help="GFA 候选点一键写入 NO 候选站点与选址属性（4.2-1）")
    gfa_sub = p_gfa.add_subparsers(dest="action", required=True)
    p_gfa_apply = gfa_sub.add_parser("apply", parents=[common], help="运行 GFA 并把新增候选落库（不写车道）")
    p_gfa_apply.add_argument("--project-id", required=True)
    p_gfa_apply.add_argument("--scenario-id", required=True)
    p_gfa_apply.add_argument("--payload", help="GFA 入参 JSON 文件（gfa / site_timezone / 费用等）")
    p_gfa_apply.add_argument("--dry-run", action="store_true", help="只输出计划与待补车道清单，不写库")
    p_gfa_apply.add_argument("--routing-mode", help="覆盖 GFA 路网模式（如 haversine 离线 / auto 真实路网）")
    p_gfa_apply.add_argument("--site-timezone", help="候选站点 timezone（缺省按所服务客户继承）")
    p_gfa_apply.set_defaults(func=_cmd_gfa)

    p_job = sub.add_parser("job", help="远端 / 本地任务管理")
    job_sub = p_job.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("status", "查询任务状态"),
        ("cancel", "取消任务"),
        ("manifest", "读取 run_manifest.json"),
        ("result", "读取结构化结果"),
    ):
        p_action = job_sub.add_parser(action, parents=[common], help=help_text)
        p_action.add_argument("job_id")
        if action == "result":
            p_action.add_argument("--include-paths", action="store_true", help="内联结果表与全路径视图")
        p_action.set_defaults(func=_cmd_job)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        backend = build_backend(args)
        return int(args.func(args, backend))
    except CliError as exc:
        payload = {
            "ok": False,
            "message": str(exc),
            "detail": exc.detail,
            "report": exc.report,
        }
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str), file=sys.stderr)
        else:
            print(f"[anylo] 失败：{exc}", file=sys.stderr)
            if exc.report:
                for line in _format_issues(exc.report):
                    print(line, file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:  # pragma: no cover - 交互中断
        print("[anylo] 已中断", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
