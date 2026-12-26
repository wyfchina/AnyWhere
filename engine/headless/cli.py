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
    ) -> dict[str, Any]:
        router = self._router
        payload, zip_bytes = _case_payload(target)
        payload.update({"level": level, "include_paths": include_paths})
        if config:
            payload["config"] = dict(config)
        level = self._guard(router._resolve_level, payload)
        input_spec = self._guard(router._prepare_job_input, payload, zip_bytes, self._cfg)

        row = self.coordinator.submit_job(
            {
                "job_type": "NO_SOLVE",
                "level": level,
                "input": input_spec,
                "config": router._config_overrides(payload),
                "include_paths": include_paths,
            },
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
        requests = router._build_batch_requests(
            self._cfg,
            payload,
            project_id=project_id,
            scenario_id=scenario_id,
            level=level,
            variants=variants,
            include_paths=include_paths,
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
    ) -> dict[str, Any]:
        return self._guard(
            self._client.solve_no,
            case_path=target,
            level=level,
            include_paths=include_paths,
            config=config,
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
    body = backend.solve_no(
        args.path,
        level=args.level,
        include_paths=args.include_paths,
        config=config,
        timeout_seconds=args.timeout_seconds,
        max_threads=args.max_threads,
    )
    written = _persist(args.out_dir, body, backend)
    _emit(body, as_json=args.json, lines=[*_summarize_solve(body), *[f"[anylo] 已写出：{i}" for i in written]])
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
