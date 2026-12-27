"""Phase 3 / 3.2：版本化 Headless OpenAPI（``/api/v1/headless/*``），3.3 增补 DES 压测端点。

把 3.1 的 :class:`engine.headless.coordinator.HeadlessJobCoordinator`、
``run_manifest.json`` 与 :class:`engine.headless.auth.ApiTokenPolicy` 暴露为企业级无头 REST API。
**不改动既有 ``/api/*`` 路由**（本路由挂在 ``/api`` 下的 ``/v1/headless`` 前缀）。
3.3 的 CLI（``engine.headless.cli``）/ SDK（``engine.headless.client``）/ MCP Server
（``engine.headless.mcp_server``）复用本模块的同一套硬门禁实现（``_prepare_job_input`` /
``_build_batch_requests`` 等），不另立口径、不提供绕过路径。

口径要点：

* **鉴权**（全局依赖注入）：未配置 ``ANYLO_API_TOKENS`` 时仅放行本机回环，非本机 ``403``；
  已配置后无论来源都必须 ``Authorization: Bearer <token>``，缺失或错误 ``401``；
* **零 ``ERROR`` 硬门禁**：``/validate`` 与 ``/no/solve`` 先跑统一校验（``schema_registry`` +
  ``validation_service`` + 跨表审计），存在任一 ``ERROR`` 一律 ``422`` 并附单元格级
  ``ValidationReport``；**请求体中的任何额外字段（含 ``skip_gate``）都不参与判定**；
* **``/batches`` 前置 P3.3 运行硬门禁**：基准情景必须先通过 ``enforce_run_gate``；
* **有状态批跑**：变体（需求乘子 / 关税乘子 / 候选站点三态）逐个展开为独立子任务，
  由协调器按并发上限调度独立子进程执行；
* **Webhook**：终态回调地址在提交时登记，投递结果独立留痕，**失败绝不改写任务状态**；
* **Phase 4 / 4.1-2 假设台账**：``/assumptions/*`` 提供假设集校验 / 落库 / 确认 / 缺口评估；
  字段规则唯一来源是 ``engine/schema_registry.py``（经 ``engine.validation_service`` 执行），
  有状态正式使用强制「版本哈希 + 确认状态」（``409 NOT_CONFIRMED`` / ``409 DATA_CHANGED``，
  无绕过开关），无状态沙盘输出显式标注 ``assumption_set_confirmed = false``。
* **Phase 4 / 4.2-1 GFA 一键入口**：``/gfa/apply`` 复用 ``engine/no/gfa_bridge.py`` 把 GFA
  **新增候选**写入 ``sites`` 与 ``site_facility_options``（``CONSIDER`` / ``initially_open=False``）；
  **绝不生成车道**（车道缺失以 ``lane_gap`` 显式报错并输出待补清单）、不覆盖已登记行、
  写入前先过运行门禁与规范校验。MCP 侧不暴露任何写库工具。
* **Phase 4 / 4.2-2 NO → DES 一键压测 + job → AOP 缺口闭环**：``/des/from-no`` 复用
  ``engine/no/des_bridge.py`` 把 NO 已解方案的开闭决策翻译成显式 DES overlay（编译前过滤未开 /
  EXCLUDE 站点及关联车道与映射；车道缺失 / 需求不可达 / 网络不连通一律 ``422`` fail-closed，
  绝不自动生成车道或臆造运价），复用 3.3 的 DES 压测与子进程协调器产出 OTIF P10/P50/P90 +
  TTR + ``run_manifest.json`` + ``des_overlay.json``；``/assumptions/evaluate-gap-from-jobs``
  （无状态）与 ``/assumptions/{id}/evaluate-gap-from-jobs``（有状态，强制假设集确认门禁）
  复用 ``engine/no/postprocess/job_financials.py`` 把已解 NO job（可选附带 DES job）确定性
  适配成 ``PlanFinancials`` 再走 4.1-1 ``evaluate_financial_gap``：经营缺口绝不改写
  ``kpi_publishable``，口径残缺只走 ``gap_publishable`` / ``gap_gate_reason``。
* **Phase 4 / 4.2-3 台账自动驱动求解**：``engine/assumption_compiler.py`` 是零 DB、零求解的
  确定性编译器（台账五表 → overlay 变体字典 + ``NoRunConfig`` 配置覆盖 + 结构化
  ``applied_assumptions``），冲突 / 非法值一律 ``422 ASSUMPTION_COMPILE_ERROR``（不按顺序静默
  覆盖），空明细或全默认条目不产生任何覆盖键（零变更恒等）。有状态 ``/batches`` 传
  ``assumption_set_id`` 时先过确认门禁再把该版本编译结果作为**公共商业假设底座**注入每个子任务
  （变体 / 矩阵作策略叠加，逐条冲突记入 ``merge_conflicts``），``result.json`` 写
  ``assumption_set_id`` / ``assumption_version_hash`` / ``applied_assumptions``；无状态
  ``/no/solve`` 支持可选内联 ``assumption_ledger``（标注 ``assumption_set_confirmed=false``）；
  ``/assumptions/compile`` 与 ``/assumptions/tradeoff-presets`` 为无状态计算型端点。
* **Phase 4 / 4.3 分权式 AI 质询 + 高管决策简报**（零 DDL：纯计算 + 产物导出）：
  ``engine/ai_governance/executive.py`` 复用既有四角色契约与隔离审计口径，围绕「商业假设台账 +
  AOP 缺口报告 + NO/DES 压测结果 + 双门禁」构建确定性分权质询管线（AI 仅强制质询、无硬否决权、
  不修改输入表 / 台账 / 求解数值、不含任何大模型估算）；``engine/no/postprocess/executive_brief.py``
  产出的简报含台账摘要与版本哈希、AOP 缺口瀑布（可加 / 非可加分列）、1..N 套方案权衡卡（库存资金
  占用与营运资金成本分列）、双门禁醒目标识（``kpi_*`` 与 ``gap_*`` 严格分离）与质询清单。
  新增 4 条路由：``POST /governance/executive-review``（无状态，强制草稿态）、
  ``POST /assumptions/{id}/executive-review``（有状态，过确认门禁）、
  ``POST /briefs/executive``（无状态，``fmt=json|html|xlsx``）、
  ``POST /assumptions/{id}/briefs/executive``（有状态，job 闭环）。既有 ``/api/governance/*`` 与
  ``POST /api/reports/export`` 零改动。
* **Phase 4 / 4.4 前端高管闭环支撑**：新增**唯一**一条只读下载路由
  ``GET /briefs/download?file=``（仅服务 ``exports_dir/briefs`` 下白名单文件名
  ``executive_brief_<8位hex>.html|xlsx``，零写库、不列目录）；``/no/solve`` 与 ``/des/from-no``
  的非成功分支统一走 ``jsonable_encoder``（job 行含 datetime 列，原先直接 ``JSONResponse``
  会报 500）。其余 4.1–4.3 端点契约零改动。
"""

from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import ValidationError

from engine.ai_governance.executive import (
    ExecutiveGovernanceError,
    run_executive_governance_review,
)
from engine.assumption_compiler import (
    AssumptionCompilation,
    AssumptionCompileError,
    build_assumption_block,
    compile_assumption_frames,
    merge_ledger_with_variant,
    tradeoff_batch_variants,
    tradeoff_presets,
)
from engine.assumption_gate import (
    AssumptionPayloadError,
    aop_target_from_frame,
    compute_assumption_set_hash,
    confirm_assumption_set,
    evaluate_assumption_gate,
    load_assumption_frames,
    normalize_assumption_frames,
)
from engine.des.contracts import DesConfig
from engine.headless.auth import ApiTokenPolicy, AuthDecision
from engine.headless.coordinator import HeadlessJobCoordinator
from engine.headless.inputs import (
    NO_TABLES_FILENAME,
    VARIANT_FIELDS,
    BundleView,
    InputMaterializeError,
    apply_variant_overlay,
    extract_case_zip,
    frames_from_records,
    materialize_case_dir,
    write_no_tables,
)
from engine.headless.jobs import (
    NO_LEVELS,
    JobExecutionError,
    build_no_config,
    load_input_bundle,
    resolve_extra_frames,
)
from engine.headless.manifest import MANIFEST_FILENAME, REQUEST_FILENAME, RESULT_FILENAME
from engine.headless.validation import report_payload, validate_case_inputs
from engine.headless.webhook import WebhookNotifier, validate_webhook_url
from engine.no.des_bridge import (
    DesBridgeError,
    build_des_overlay,
    load_no_result_tables,
    prepare_des_with_overlay,
)
from engine.no.gfa_apply import build_gfa_apply_plan
from engine.no.postprocess.executive_brief import (
    ExecutiveBriefError,
    build_executive_brief,
    render_executive_brief_html,
    write_executive_brief_xlsx,
)
from engine.no.postprocess.executive_evidence import (
    build_plan_evidence_from_jobs,
    merge_assumption_evidence,
)
from engine.no.postprocess.financial_gap import PlanFinancials, evaluate_financial_gap
from engine.no.postprocess.job_financials import (
    JobFinancialsError,
    build_gap_inputs_from_jobs,
    plan_financials_payload,
)
from engine.routing import GfaConfig, RoutingProviderUnavailableError, run_greenfield_analysis
from engine.run_gate import evaluate_run_gate
from engine.scenario_loader import load_case_scenario
from engine.storage.repository import (
    HEADLESS_TERMINAL_STATUSES,
    list_headless_batch_items,
    load_bundle_from_db,
    load_no_scenario_table,
    save_business_assumption_set,
    update_no_scenario_table_in_db,
    update_scenario_table_in_db,
)
from engine.validation_service import ROW_LEVEL_CODES, coerce_rows, rebase_table_issues, validate_frame
from web.api.config import AppConfig
from web.api.deps import get_app_config
from web.api.routers.routing import _make_routing_service
from web.api.run_gate import enforce_run_gate

#: 无状态输入物化目录（相对 ``runs_dir``）
INPUT_DIRNAME = "headless_inputs"

#: 求解参数白名单（顶层字段 → ``NoRunConfig`` 字段）
_SOLVE_PARAM_KEYS: tuple[str, ...] = (
    "solver_preference",
    "solution_pool_size",
    "time_limit_seconds",
)


# ---------------------------------------------------------------------------
# 鉴权与依赖
# ---------------------------------------------------------------------------


def require_api_token(request: Request) -> AuthDecision:
    """全局鉴权依赖：未配置 token 仅放行回环（否则 ``403``）；配置后强制 Bearer（否则 ``401``）。"""
    policy = ApiTokenPolicy.from_env()
    client_host = request.client.host if request.client is not None else None
    decision = policy.authorize(
        client_host=client_host,
        authorization_header=request.headers.get("authorization"),
    )
    if decision.allowed:
        return decision
    detail = {"error": "UNAUTHORIZED" if policy.configured else "FORBIDDEN", "reason": decision.reason}
    if policy.configured:
        raise HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})
    raise HTTPException(status_code=403, detail=detail)


def get_coordinator(request: Request) -> HeadlessJobCoordinator:
    coordinator = getattr(request.app.state, "headless_coordinator", None)
    if coordinator is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "HEADLESS_UNAVAILABLE", "message": "headless 协调器未初始化"},
        )
    return coordinator


def get_notifier(request: Request) -> WebhookNotifier | None:
    return getattr(request.app.state, "headless_notifier", None)


#: 全局鉴权依赖注入（未配置 token 仅放行回环；配置后强制 Bearer）
router = APIRouter(
    prefix="/v1/headless",
    tags=["headless"],
    dependencies=[Depends(require_api_token)],
)


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------


def _new_input_dir(cfg: AppConfig) -> Path:
    path = Path(cfg.runs_dir) / INPUT_DIRNAME / f"IN_{uuid.uuid4().hex[:16]}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def _job_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in dict(row).items() if key != "created"}


def _manifest_summary(manifest: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not manifest:
        return None
    keys = (
        "manifest_version",
        "job_id",
        "job_type",
        "status",
        "solve_status",
        "level",
        "created_at",
        "started_at",
        "finished_at",
        "elapsed_seconds",
        "git_commit",
        "python_version",
        "anylo_version",
        "input_sha256",
        "config_sha256",
        "output_sha256",
        "solver_name",
        "solver_version",
        "is_mip",
        "mip_gap",
        "seed",
        "timeout_seconds",
        "max_threads",
        "objective_total",
        "kpi_publishable",
        "kpi_gate_reason",
        "warnings_count",
        "errors_count",
        "error_code",
        "error_message",
        "artifact_files",
    )
    return {key: manifest.get(key) for key in keys}


def _read_tables(job_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """读取任务目录下的结果表与全路径视图（``tables/*.csv``、``tables/paths/*.csv``）。"""
    tables: dict[str, list[dict[str, Any]]] = {}
    base = job_dir / "tables"
    if not base.is_dir():
        return tables
    for csv_path in sorted(base.rglob("*.csv")):
        rel = csv_path.relative_to(job_dir).as_posix()
        try:
            frame = pd.read_csv(csv_path, keep_default_na=True)
        except (OSError, ValueError):  # pragma: no cover - 产物损坏按缺表处理
            continue
        tables[rel] = frame.to_dict(orient="records")
    return tables


def _as_bool(value: Any, default: bool = False) -> bool:
    """布尔参数归一（JSON 布尔与查询串/表单字符串都支持）。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "on"}


def _config_overrides(payload: Mapping[str, Any]) -> dict[str, Any]:
    raw = payload.get("config")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error": "CONFIG_INVALID", "message": f"config 不是合法 JSON：{exc}"},
            ) from exc
    if raw is not None and not isinstance(raw, Mapping):
        raise HTTPException(
            status_code=422, detail={"error": "CONFIG_INVALID", "message": "config 必须是对象"}
        )
    config = dict(raw or {})
    for key in _SOLVE_PARAM_KEYS:
        if payload.get(key) is not None:
            config[key] = payload[key]
    return config


def _resolve_webhook(payload: Mapping[str, Any]) -> str | None:
    raw = payload.get("webhook_url")
    if raw in (None, ""):
        return None
    try:
        return validate_webhook_url(str(raw))
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail={"error": "WEBHOOK_INVALID", "message": str(exc)}
        ) from exc


def _idempotency_key(request: Request, payload: Mapping[str, Any]) -> str | None:
    header = request.headers.get("Idempotency-Key") or request.headers.get("idempotency-key")
    value = header if header else payload.get("idempotency_key")
    return str(value) if value else None


async def _read_input(request: Request) -> tuple[dict[str, Any], bytes | None]:
    """读取请求输入：JSON 表字典 / ZIP 案例包（``application/zip`` 或 multipart ``file``）。"""
    params = {key: value for key, value in request.query_params.items()}
    content_type = (request.headers.get("content-type") or "").lower()

    if content_type.startswith("application/json"):
        try:
            body = await request.json()
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=400, detail={"error": "BAD_JSON", "message": str(exc)}
            ) from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail={"error": "BAD_JSON", "message": "请求体必须是 JSON 对象"})
        return {**params, **body}, None

    if content_type.startswith(("application/zip", "application/octet-stream")):
        return params, await request.body()

    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        upload = form.get("file") or form.get("package")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(
                status_code=400,
                detail={"error": "BAD_REQUEST", "message": "multipart 需提供 file 字段（ZIP 案例包）"},
            )
        fields = {key: str(value) for key, value in form.items() if isinstance(value, str)}
        return {**params, **fields}, await upload.read()

    raise HTTPException(
        status_code=415,
        detail={"error": "UNSUPPORTED_MEDIA_TYPE", "message": f"不支持的 Content-Type：{content_type}"},
    )


# ---------------------------------------------------------------------------
# 无状态输入：物化 → 装载 → 校验
# ---------------------------------------------------------------------------


def _prepare_case(
    payload: Mapping[str, Any], zip_bytes: bytes | None, work_dir: Path
) -> tuple[dict[str, Any], Any, dict[str, pd.DataFrame]]:
    """把请求输入物化成案例目录并装载，返回 ``(input_spec, bundle, no_tables)``。"""
    scenario = str(payload.get("scenario") or "baseline")
    if zip_bytes is not None:
        case_dir, no_tables = extract_case_zip(zip_bytes, target_dir=work_dir / "case")
    else:
        tables = payload.get("tables")
        if not isinstance(tables, Mapping) or not tables:
            raise InputMaterializeError("请求需提供 tables（表名 → 记录列表）或上传 ZIP 案例包")
        no_tables = frames_from_records(payload.get("no_tables") or {})
        case_dir = materialize_case_dir(
            tables,
            target_dir=work_dir / "case",
            case_id=str(payload.get("case_id") or f"headless_{work_dir.name}"),
            description=str(payload.get("description") or ""),
            horizon_start=payload.get("horizon_start"),
            horizon_weeks=int(payload.get("horizon_weeks") or 12),
            scenario=scenario,
            scenario_overlay=payload.get("scenario_overlay"),
        )

    input_spec: dict[str, Any] = {"case_dir": str(case_dir), "scenario": scenario}
    if no_tables:
        input_spec["no_tables_path"] = str(write_no_tables(no_tables, work_dir / NO_TABLES_FILENAME))
    bundle = load_case_scenario(case_dir, scenario)
    return input_spec, bundle, no_tables


def _load_and_validate(
    payload: Mapping[str, Any], zip_bytes: bytes | None, work_dir: Path
) -> tuple[dict[str, Any], Any]:
    try:
        input_spec, bundle, no_tables = _prepare_case(payload, zip_bytes, work_dir)
    except InputMaterializeError as exc:
        raise HTTPException(
            status_code=422, detail={"error": "INPUT_INVALID", "message": str(exc)}
        ) from exc
    except Exception as exc:  # noqa: BLE001 - 装载期 fail-closed 一律按输入非法上报
        raise HTTPException(
            status_code=422,
            detail={"error": "INPUT_INVALID", "message": f"案例装载失败：{type(exc).__name__}: {exc}"},
        ) from exc
    report = validate_case_inputs(bundle, no_tables=no_tables)
    return input_spec, report


def _enforce_zero_error(report: Any) -> None:
    """零 ``ERROR`` 硬门禁：存在任一 ``ERROR`` 即 ``422``（**无任何绕过参数**）。"""
    if report.blocking:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "VALIDATION_ERROR",
                "message": (
                    f"输入校验存在 {len(report.errors)} 个 ERROR，按零 ERROR 硬门禁拒绝"
                    "（请求体中的任何额外字段都不参与判定）"
                ),
                "report": report_payload(report),
            },
        )


def _prepare_job_input(
    payload: Mapping[str, Any],
    zip_bytes: bytes | None,
    cfg: AppConfig,
    *,
    project_id: str = "",
    scenario_id: str = "",
) -> dict[str, Any]:
    """装配任务输入规格（CLI / MCP 复用同一套硬门禁，零绕过）。

    * 有状态（同时给出 ``project_id`` 与 ``scenario_id``）：先过 P3.3 运行硬门禁；
    * 无状态：物化案例 → 规范校验 → 零 ``ERROR`` 硬门禁。
    """
    if project_id or scenario_id:
        if not project_id or not scenario_id:
            raise HTTPException(
                status_code=422,
                detail={"error": "BAD_REQUEST", "message": "有状态模式需同时提供 project_id 与 scenario_id"},
            )
        enforce_run_gate(cfg, project_id, scenario_id)
        return {
            "db_path": str(cfg.project_db),
            "project_id": project_id,
            "scenario_id": scenario_id,
        }
    work_dir = _new_input_dir(cfg)
    input_spec, report = _load_and_validate(payload, zip_bytes, work_dir)
    _enforce_zero_error(report)
    return input_spec


def _resolve_level(payload: Mapping[str, Any]) -> str:
    level = str(payload.get("level") or "L0").upper()
    if level not in NO_LEVELS:
        raise HTTPException(
            status_code=422,
            detail={"error": "UNSUPPORTED_LEVEL", "message": f"不支持的层级：{level}（可选 {list(NO_LEVELS)}）"},
        )
    return level


def _register_webhook(notifier: WebhookNotifier | None, key: str, url: str | None) -> None:
    if notifier is None or not url:
        return
    try:
        notifier.register(key, url)
    except ValueError as exc:  # pragma: no cover - 已前置校验
        raise HTTPException(
            status_code=422, detail={"error": "WEBHOOK_INVALID", "message": str(exc)}
        ) from exc


def _result_response(row: Mapping[str, Any], *, include_tables: bool) -> dict[str, Any]:
    job_dir = Path(str(row["artifact_dir"]))
    result = _read_json(job_dir / RESULT_FILENAME)
    manifest = _read_json(job_dir / MANIFEST_FILENAME)
    payload: dict[str, Any] = {
        "job": _job_payload(row),
        "result": result,
        "manifest_summary": _manifest_summary(manifest),
    }
    if include_tables:
        payload["tables"] = _read_tables(job_dir)
    return payload


def _job_links(job_id: str) -> dict[str, str]:
    base = f"/api/v1/headless/jobs/{job_id}"
    return {"self": base, "manifest": f"{base}/manifest", "result": f"{base}/result", "cancel": f"{base}/cancel"}


# ---------------------------------------------------------------------------
# 无状态校验
# ---------------------------------------------------------------------------


@router.post("/validate")
async def validate_inputs(
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """无状态规范校验：JSON 表字典或 ZIP 案例包 → 单元格级 ``ValidationReport``（不写工程库）。"""
    payload, zip_bytes = await _read_input(request)
    work_dir = _new_input_dir(cfg)
    _input_spec, report = _load_and_validate(payload, zip_bytes, work_dir)
    _enforce_zero_error(report)
    return {
        "ok": True,
        "report": report_payload(report),
        "input_dir": str(work_dir),
        "note": "仅校验，未写入工程库；未执行求解",
    }


# ---------------------------------------------------------------------------
# 无状态单次求解
# ---------------------------------------------------------------------------


@router.post("/no/solve")
async def solve_no(
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
    notifier: WebhookNotifier | None = Depends(get_notifier),
) -> Any:
    """无状态单次 NO 求解：默认异步 ``202`` + ``job_id``；``sync=true`` 阻塞等待并返回完整结果。"""
    payload, zip_bytes = await _read_input(request)
    level = _resolve_level(payload)
    webhook_url = _resolve_webhook(payload)
    idempotency_key = _idempotency_key(request, payload)
    sync = _as_bool(payload.get("sync"))
    include_paths = _as_bool(payload.get("include_paths"))
    timeout_seconds = payload.get("timeout_seconds")
    max_threads = payload.get("max_threads")

    work_dir = _new_input_dir(cfg)
    input_spec, report = _load_and_validate(payload, zip_bytes, work_dir)
    _enforce_zero_error(report)

    job_request: dict[str, Any] = {
        "job_type": "NO_SOLVE",
        "level": level,
        "input": input_spec,
        "config": _config_overrides(payload),
        "include_paths": include_paths,
    }

    # 4.2-3 无状态沙盘：可选内联假设台账（不要求入库确认，结果显式标注
    # assumption_set_confirmed=false）；编译口径与有状态 /batches 完全一致。
    _apply_stateless_ledger(job_request, payload)

    row = coordinator.submit_job(
        job_request,
        job_type="NO_SOLVE",
        idempotency_key=idempotency_key,
        timeout_seconds=None if timeout_seconds is None else float(timeout_seconds),
        max_threads=None if max_threads is None else int(max_threads),
    )
    job_id = str(row["job_id"])
    if row.get("created"):
        _register_webhook(notifier, job_id, webhook_url)

    if not sync:
        return JSONResponse(
            status_code=202,
            content={
                "job_id": job_id,
                "status": row["status"],
                "created": bool(row.get("created")),
                "idempotency_key": idempotency_key,
                "links": _job_links(job_id),
            },
        )

    wait_seconds = float(timeout_seconds) + 60.0 if timeout_seconds else 3600.0
    final = coordinator.wait_for(job_id, timeout_seconds=wait_seconds)
    body = _result_response(final, include_tables=include_paths)
    if str(final["status"]) != "SUCCEEDED":
        # 4.4 卫生修复：job 行含 datetime 列，必须走 jsonable_encoder，否则 JSONResponse 报 500
        return JSONResponse(
            status_code=409,
            content=jsonable_encoder({"error": f"JOB_{final['status']}", **body}),
        )
    return body


# ---------------------------------------------------------------------------
# 有状态批跑
# ---------------------------------------------------------------------------


def _expand_variants(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """展开变体：显式 ``variants`` 列表 + ``matrix``（按变体字段做笛卡尔积）。"""
    variants: list[dict[str, Any]] = []
    for item in payload.get("variants") or ():
        if not isinstance(item, Mapping):
            raise HTTPException(
                status_code=422, detail={"error": "VARIANT_INVALID", "message": "variants 必须是对象列表"}
            )
        variants.append(dict(item))

    matrix = payload.get("matrix") or {}
    if matrix:
        if not isinstance(matrix, Mapping):
            raise HTTPException(
                status_code=422, detail={"error": "VARIANT_INVALID", "message": "matrix 必须是对象"}
            )
        unknown = sorted(set(matrix) - set(VARIANT_FIELDS))
        if unknown:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "VARIANT_INVALID",
                    "message": f"matrix 含未知变体字段：{unknown}（可选 {list(VARIANT_FIELDS)}）",
                },
            )
        keys = list(matrix)
        combos: list[dict[str, Any]] = [{}]
        for key in keys:
            values = matrix[key]
            if not isinstance(values, (list, tuple)) or not values:
                raise HTTPException(
                    status_code=422,
                    detail={"error": "VARIANT_INVALID", "message": f"matrix[{key}] 必须是非空列表"},
                )
            combos = [{**combo, key: value} for combo in combos for value in values]
        variants.extend(combos)

    if not variants:
        raise HTTPException(
            status_code=422,
            detail={"error": "VARIANT_INVALID", "message": "需提供 variants 或 matrix（至少一个变体）"},
        )
    for index, variant in enumerate(variants):
        unknown = sorted(set(variant) - set(VARIANT_FIELDS) - {"config"})
        if unknown:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "VARIANT_INVALID",
                    "message": f"变体 #{index} 含未知字段：{unknown}（可选 {list(VARIANT_FIELDS)} + config）",
                },
            )
    return variants


def _build_batch_requests(
    cfg: AppConfig,
    payload: Mapping[str, Any],
    *,
    project_id: str,
    scenario_id: str,
    level: str,
    variants: list[dict[str, Any]],
    include_paths: bool,
    assumption: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """展开变体并生成子任务请求列表（CLI 批跑复用，与端点口径一致）。

    4.2-3：给出 ``assumption``（``_stateful_assumption_context`` 的产物）时，把台账编译出的
    overlay / config 作为**公共商业假设底座**注入每个子任务，并在请求里附带
    ``assumption`` 留痕块（子进程写入 ``result.json``）；缺省时行为与既有契约完全一致。
    """
    base_config = _config_overrides(payload)
    requests: list[dict[str, Any]] = []
    for variant in variants:
        block: dict[str, Any] | None = None
        if assumption is None:
            merged_config = dict(base_config)
            merged_config.update(dict(variant.get("config") or {}))
            request_variant = {key: value for key, value in variant.items() if key != "config"}
        else:
            compilation: AssumptionCompilation = assumption["compilation"]
            try:
                merged = merge_ledger_with_variant(compilation, variant, base_config=base_config)
            except AssumptionCompileError as exc:
                raise _compile_error(exc) from exc
            merged_config = merged.config
            request_variant = merged.variant
            block = build_assumption_block(
                assumption_set_id=str(assumption["assumption_set_id"]),
                version_hash=str(assumption["version_hash"]),
                confirmed=bool(assumption["confirmed"]),
                applied_assumptions=compilation.applied_assumptions,
                merge_conflicts=merged.merge_conflicts,
            )
        request: dict[str, Any] = {
            "job_type": "NO_SOLVE",
            "level": level,
            "input": {
                "db_path": str(cfg.project_db),
                "project_id": project_id,
                "scenario_id": scenario_id,
            },
            "config": merged_config,
            "variant": request_variant,
            "include_paths": include_paths,
        }
        if block is not None:
            request["assumption"] = block
        requests.append(request)
    return requests


@router.post("/batches")
async def create_batch(
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
    notifier: WebhookNotifier | None = Depends(get_notifier),
) -> Any:
    """有状态工程情景参数矩阵批跑（前置 P3.3 运行硬门禁，零绕过）。"""
    payload, _zip_bytes = await _read_input(request)
    project_id = str(payload.get("project_id") or "")
    scenario_id = str(payload.get("scenario_id") or "")
    if not project_id or not scenario_id:
        raise HTTPException(
            status_code=422,
            detail={"error": "BAD_REQUEST", "message": "需提供 project_id 与 scenario_id"},
        )
    webhook_url = _resolve_webhook(payload)
    idempotency_key = _idempotency_key(request, payload)
    level = _resolve_level(payload)
    variants = _expand_variants(payload)

    # P3.3 运行硬门禁：ERROR / csv_sync_pending / 未确认 / DATA_CHANGED 一律 409/422 拒绝
    enforce_run_gate(cfg, project_id, scenario_id)

    # 4.1-2 假设集门禁（可选）：一旦提供 assumption_set_id 即强制校验版本哈希 + 确认状态，
    # 无任何绕过开关；缺省时行为与既有契约完全一致。
    # 4.2-3：过门禁后把该假设集当前版本编译成 overlay / config，作为本次批跑的公共商业假设底座。
    assumption_set_id = str(payload.get("assumption_set_id") or "").strip()
    assumption_context: dict[str, Any] | None = None
    if assumption_set_id:
        assumption_context = _stateful_assumption_context(
            cfg, project_id, scenario_id, assumption_set_id
        )

    timeout_seconds = payload.get("timeout_seconds")
    max_threads = payload.get("max_threads")
    include_paths = _as_bool(payload.get("include_paths"))

    requests = _build_batch_requests(
        cfg,
        payload,
        project_id=project_id,
        scenario_id=scenario_id,
        level=level,
        variants=variants,
        include_paths=include_paths,
        assumption=assumption_context,
    )

    batch = coordinator.submit_batch(
        requests,
        batch_type="BATCH_SWEEP",
        idempotency_key=idempotency_key,
        timeout_seconds=None if timeout_seconds is None else float(timeout_seconds),
        max_threads=None if max_threads is None else int(max_threads),
    )
    batch_id = str(batch["batch_id"])
    if batch.get("created"):
        _register_webhook(notifier, batch_id, webhook_url)

    return JSONResponse(
        status_code=202,
        content={
            "batch_id": batch_id,
            "status": batch["status"],
            "created": bool(batch.get("created")),
            "total_items": batch.get("total_items"),
            "idempotency_key": idempotency_key,
            "jobs": [str(job["job_id"]) for job in (batch.get("jobs") or ())],
            "links": {
                "self": f"/api/v1/headless/batches/{batch_id}",
                "cancel": f"/api/v1/headless/batches/{batch_id}/cancel",
            },
        },
    )


def _comparison_rows(jobs: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for job in jobs:
        if str(job.get("status")) != "SUCCEEDED":
            continue
        result = _read_json(Path(str(job["artifact_dir"])) / RESULT_FILENAME) or {}
        summary = result.get("summary") or {}
        service = summary.get("service") or {}
        rows.append(
            {
                "job_id": str(job.get("job_id")),
                "variant": result.get("variant"),
                "solve_status": result.get("solve_status"),
                "objective_total": result.get("objective_total"),
                "cost_breakdown": summary.get("cost_breakdown") or {},
                "service_level": service.get("service_level"),
                "unmet_qty": service.get("unmet_qty"),
                "kpi_publishable": result.get("kpi_publishable"),
                "kpi_gate_reason": result.get("kpi_gate_reason"),
                "input_sha256": result.get("input_sha256"),
                "output_sha256": result.get("output_sha256"),
                "pareto_front": False,
                "recommended": False,
            }
        )
    return rows


def _mark_pareto(rows: list[dict[str, Any]]) -> None:
    """帕累托非支配标记：``objective_total`` 最小化 × ``service_level`` 最大化。"""
    candidates = [
        row
        for row in rows
        if isinstance(row.get("objective_total"), (int, float))
        and isinstance(row.get("service_level"), (int, float))
    ]
    for row in candidates:
        dominated = any(
            other is not row
            and other["objective_total"] <= row["objective_total"]
            and other["service_level"] >= row["service_level"]
            and (
                other["objective_total"] < row["objective_total"]
                or other["service_level"] > row["service_level"]
            )
            for other in candidates
        )
        row["pareto_front"] = not dominated
    front = [row for row in candidates if row["pareto_front"]]
    if front:
        best = min(front, key=lambda row: (row["objective_total"], -row["service_level"]))
        best["recommended"] = True


@router.get("/batches/{batch_id}")
def get_batch(
    batch_id: str,
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> dict[str, Any]:
    """批次总状态、各子项进度、已完成项横向对比汇总表与帕累托非支配推荐标记。"""
    # 读端点先推进一次调度，保证批次汇总状态不落后于子任务终态（与取消端点一致）
    coordinator.poll()
    batch = coordinator.get_batch(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail={"error": "BATCH_NOT_FOUND", "batch_id": batch_id})

    items = list_headless_batch_items(coordinator.db_url_or_path, batch_id)
    jobs = coordinator.list_jobs(batch_id=batch_id)
    by_id = {str(job["job_id"]): job for job in jobs}
    ordered = [by_id[str(item["job_id"])] for item in items if str(item["job_id"]) in by_id]
    if not ordered:
        ordered = jobs

    statuses = Counter(str(job["status"]) for job in ordered)
    rows = _comparison_rows(ordered)
    _mark_pareto(rows)

    return {
        "batch": dict(batch),
        "items": [
            {
                "job_id": str(job["job_id"]),
                "sequence": next(
                    (int(item["sequence"]) for item in items if str(item["job_id"]) == str(job["job_id"])),
                    None,
                ),
                "status": str(job["status"]),
                "error_code": job.get("error_code"),
                "error_message": job.get("error_message"),
                "started_at": job.get("started_at"),
                "finished_at": job.get("finished_at"),
            }
            for job in ordered
        ],
        "progress": {
            "total": len(ordered),
            "by_status": dict(statuses),
            "succeeded": statuses.get("SUCCEEDED", 0),
        },
        "comparison": rows,
        "pareto": {
            "axes": {"minimize": ["objective_total"], "maximize": ["service_level"]},
            "front": [row["job_id"] for row in rows if row["pareto_front"]],
            "recommended_job_id": next(
                (row["job_id"] for row in rows if row["recommended"]), None
            ),
        },
    }


@router.post("/batches/{batch_id}/cancel")
def cancel_batch(
    batch_id: str,
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> dict[str, Any]:
    """批量取消：排队中的子任务直接置 ``CANCELLED``，运行中的真实终止子进程树。"""
    batch = coordinator.get_batch(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail={"error": "BATCH_NOT_FOUND", "batch_id": batch_id})

    cancelled: list[str] = []
    already_terminal: list[str] = []
    for job in coordinator.list_jobs(batch_id=batch_id):
        job_id = str(job["job_id"])
        if str(job["status"]) in HEADLESS_TERMINAL_STATUSES:
            already_terminal.append(job_id)
            continue
        coordinator.cancel_job(job_id)
        cancelled.append(job_id)
    coordinator.poll()

    return {
        "batch_id": batch_id,
        "cancelled": cancelled,
        "already_terminal": already_terminal,
        "batch": coordinator.get_batch(batch_id),
    }


# ---------------------------------------------------------------------------
# 任务全生命周期与审计产物
# ---------------------------------------------------------------------------


@router.get("/jobs")
def list_jobs(
    status: str | None = Query(default=None),
    batch_id: str | None = Query(default=None),
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> dict[str, Any]:
    """任务列表（支持按 ``status`` / ``batch_id`` 筛选）。"""
    rows = coordinator.list_jobs(status=status, batch_id=batch_id)
    return {"jobs": [_job_payload(row) for row in rows], "count": len(rows)}


def _require_job(coordinator: HeadlessJobCoordinator, job_id: str) -> Mapping[str, Any]:
    row = coordinator.get_job(job_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"error": "JOB_NOT_FOUND", "job_id": job_id})
    return row


@router.get("/jobs/{job_id}")
def get_job(
    job_id: str,
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> dict[str, Any]:
    """任务状态、进度、错误码与摘要。"""
    row = _require_job(coordinator, job_id)
    return {"job": _job_payload(row), "links": _job_links(job_id)}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(
    job_id: str,
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> dict[str, Any]:
    """触发真实子进程取消（``QUEUED`` 不派发；``RUNNING`` 强杀进程树）。"""
    _require_job(coordinator, job_id)
    row = coordinator.cancel_job(job_id)
    return {"job": _job_payload(row), "cancelled": bool(row.get("cancelled"))}


@router.get("/jobs/{job_id}/manifest")
def get_manifest(
    job_id: str,
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> Response:
    """返回不可变 ``run_manifest.json`` 原文（字节级原样返回）。"""
    row = _require_job(coordinator, job_id)
    path = Path(str(row["artifact_dir"])) / MANIFEST_FILENAME
    if not path.is_file():
        raise HTTPException(
            status_code=409,
            detail={"error": "MANIFEST_NOT_READY", "status": row["status"], "job_id": job_id},
        )
    return Response(content=path.read_text(encoding="utf-8"), media_type="application/json")


@router.get("/jobs/{job_id}/result")
def get_result(
    job_id: str,
    include_tables: bool = Query(default=False),
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> dict[str, Any]:
    """结构化求解结果、全路径视图（``include_tables=true`` 时内联）与结构化 IIS。"""
    row = _require_job(coordinator, job_id)
    path = Path(str(row["artifact_dir"])) / RESULT_FILENAME
    if not path.is_file():
        raise HTTPException(
            status_code=409,
            detail={"error": "RESULT_NOT_READY", "status": row["status"], "job_id": job_id},
        )
    return _result_response(row, include_tables=include_tables)


# ---------------------------------------------------------------------------
# 3.3：DES 多 Replication 随机压测
# ---------------------------------------------------------------------------


def _des_config_overrides(payload: Mapping[str, Any]) -> dict[str, Any]:
    """装配 ``DesConfig`` 覆盖（``des_config`` + 顶层 ``replications`` / ``seed``），提前 fail-closed。"""
    raw = payload.get("des_config")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error": "CONFIG_INVALID", "message": f"des_config 不是合法 JSON：{exc}"},
            ) from exc
    if raw is not None and not isinstance(raw, Mapping):
        raise HTTPException(
            status_code=422, detail={"error": "CONFIG_INVALID", "message": "des_config 必须是对象"}
        )
    overrides = dict(raw or {})
    if payload.get("replications") is not None:
        try:
            overrides["n_replications"] = int(payload["replications"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422,
                detail={"error": "CONFIG_INVALID", "message": f"replications 必须是整数：{exc}"},
            ) from exc
    if payload.get("seed") is not None:
        try:
            overrides["base_seed"] = int(payload["seed"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422,
                detail={"error": "CONFIG_INVALID", "message": f"seed 必须是整数：{exc}"},
            ) from exc
    try:
        DesConfig(**overrides)
    except Exception as exc:  # noqa: BLE001 - 非法参数一律 422（与 worker 侧口径一致）
        raise HTTPException(
            status_code=422, detail={"error": "CONFIG_INVALID", "message": f"DesConfig 构造失败：{exc}"}
        ) from exc
    return overrides


@router.post("/des/stress-test")
async def des_stress_test(
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
    notifier: WebhookNotifier | None = Depends(get_notifier),
) -> Any:
    """DES 多 Replication 随机压测：有状态（运行硬门禁）或无状态（零 ERROR 硬门禁）。

    产出 OTIF P10/P50/P90 置信带、TTR 分布与 ``run_manifest.json``；默认异步 ``202``，
    ``sync=true`` 阻塞等待并返回完整结果（任务非 ``SUCCEEDED`` → ``409``）。
    """
    payload, zip_bytes = await _read_input(request)
    webhook_url = _resolve_webhook(payload)
    idempotency_key = _idempotency_key(request, payload)
    sync = _as_bool(payload.get("sync"))
    timeout_seconds = payload.get("timeout_seconds")
    max_threads = payload.get("max_threads")
    des_config = _des_config_overrides(payload)

    project_id = str(payload.get("project_id") or "")
    scenario_id = str(payload.get("scenario_id") or "")
    input_spec = _prepare_job_input(
        payload, zip_bytes, cfg, project_id=project_id, scenario_id=scenario_id
    )

    job_request: dict[str, Any] = {
        "job_type": "DES_STRESS",
        "input": input_spec,
        "des_config": des_config,
    }
    row = coordinator.submit_job(
        job_request,
        job_type="DES_STRESS",
        idempotency_key=idempotency_key,
        timeout_seconds=None if timeout_seconds is None else float(timeout_seconds),
        max_threads=None if max_threads is None else int(max_threads),
    )
    job_id = str(row["job_id"])
    if row.get("created"):
        _register_webhook(notifier, job_id, webhook_url)

    if not sync:
        return JSONResponse(
            status_code=202,
            content={
                "job_id": job_id,
                "status": row["status"],
                "created": bool(row.get("created")),
                "idempotency_key": idempotency_key,
                "links": _job_links(job_id),
            },
        )

    wait_seconds = float(timeout_seconds) + 60.0 if timeout_seconds else 3600.0
    final = coordinator.wait_for(job_id, timeout_seconds=wait_seconds)
    body = _result_response(final, include_tables=False)
    if str(final["status"]) != "SUCCEEDED":
        return JSONResponse(status_code=409, content={"error": f"JOB_{final['status']}", **body})
    return body


# ---------------------------------------------------------------------------
# Phase 4 / 4.1-2：商业假设台账 + AOP 目标 + 确认门禁
# ---------------------------------------------------------------------------

#: 方案财务字段（无状态缺口评估的显式入参；未知字段 fail-closed）
_PLAN_NUMERIC_FIELDS: tuple[str, ...] = (
    "revenue_cny",
    "gross_profit_cny",
    "working_capital_cny",
    "working_capital_cost_cny",
    "otif_p10",
    "otif_p50",
    "otif_p90",
    "ttr_p90_days",
)
_PLAN_FIELDS: tuple[str, ...] = (
    "plan_id",
    "label",
    *_PLAN_NUMERIC_FIELDS,
    "cost_structure",
    "caliber_gaps",
    "kpi_publishable",
    "kpi_gate_reason",
    "notes",
)


async def _read_optional_json(request: Request) -> dict[str, Any]:
    """读取「JSON 体（可缺省）+ 查询串」合并后的载荷。"""
    params = {key: value for key, value in request.query_params.items()}
    content_type = (request.headers.get("content-type") or "").lower()
    if not content_type.startswith("application/json"):
        return params
    raw = await request.body()
    if not raw.strip():
        return params
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=400, detail={"error": "BAD_JSON", "message": str(exc)}
        ) from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail={"error": "BAD_JSON", "message": "请求体必须是 JSON 对象"})
    return {**params, **body}


def _assumption_scope(payload: Mapping[str, Any]) -> tuple[str, str]:
    project_id = str(payload.get("project_id") or "").strip()
    scenario_id = str(payload.get("scenario_id") or "").strip()
    if not project_id or not scenario_id:
        raise HTTPException(
            status_code=422,
            detail={"error": "BAD_REQUEST", "message": "需提供 project_id 与 scenario_id"},
        )
    return project_id, scenario_id


def _normalize_or_422(payload: Mapping[str, Any]) -> tuple[dict[str, pd.DataFrame], Any]:
    """按 registry 统一校验假设集载荷；存在 ``ERROR`` 一律 ``422``（无绕过参数）。"""
    try:
        frames, report = normalize_assumption_frames(payload)
    except AssumptionPayloadError as exc:
        raise HTTPException(
            status_code=422, detail={"error": "ASSUMPTION_PAYLOAD_INVALID", "message": str(exc)}
        ) from exc
    if report.blocking:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "VALIDATION_ERROR",
                "message": (
                    f"假设集存在 {len(report.errors)} 个 ERROR，按零 ERROR 硬门禁拒绝"
                    "（请求体中的任何额外字段都不参与判定）"
                ),
                "report": report_payload(report),
            },
        )
    return frames, report


def _frames_payload(frames: Mapping[str, pd.DataFrame]) -> dict[str, list[dict[str, Any]]]:
    return {
        "assumption_set": frames["business_assumption_sets"].to_dict(orient="records"),
        "assumptions": frames["business_assumptions"].to_dict(orient="records"),
        "aop_targets": frames["aop_targets"].to_dict(orient="records"),
        # 4.2-3：候选站点取舍与运行口径参数（Q8-A 新增独立表）
        "site_states": frames["business_assumption_site_states"].to_dict(orient="records"),
        "run_params": frames["business_assumption_run_params"].to_dict(orient="records"),
    }


def _compile_error(exc: AssumptionCompileError) -> HTTPException:
    """台账编译冲突 / 非法值一律 ``422``（无绕过开关）。"""
    return HTTPException(status_code=422, detail=exc.to_dict())


def _compile_or_422(frames: Mapping[str, pd.DataFrame]) -> AssumptionCompilation:
    try:
        return compile_assumption_frames(frames)
    except AssumptionCompileError as exc:
        raise _compile_error(exc) from exc


def _stateful_assumption_context(
    cfg: AppConfig, project_id: str, scenario_id: str, assumption_set_id: str
) -> dict[str, Any]:
    """有状态：先过假设集确认门禁（零绕过），再把当前版本编译成 overlay / config。"""
    try:
        decision = evaluate_assumption_gate(
            cfg.project_db, project_id, scenario_id, assumption_set_id
        )
    except KeyError as exc:
        raise _not_found(project_id, scenario_id, assumption_set_id) from exc
    _raise_assumption_gate(decision)
    frames = load_assumption_frames(cfg.project_db, project_id, scenario_id, assumption_set_id)
    return {
        "compilation": _compile_or_422(frames),
        "assumption_set_id": assumption_set_id,
        "version_hash": decision.version_hash,
        "confirmed": True,
    }


def _stateless_ledger_compilation(payload: Mapping[str, Any]) -> tuple[AssumptionCompilation, str, str]:
    """无状态：内联台账载荷 → ``(编译结果, 假设集编码, 版本哈希)``；不要求入库确认。"""
    frames, _report = _normalize_or_422(payload)
    header = frames["business_assumption_sets"].to_dict(orient="records")[0]
    compilation = _compile_or_422(frames)
    return compilation, str(header["assumption_set_id"]), compute_assumption_set_hash(frames)


def _preview_variant(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """编译预览用的可选变体（字段白名单与 ``/batches`` 一致，未知字段 ``422``）。"""
    raw = payload.get("variant")
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise HTTPException(
            status_code=422, detail={"error": "VARIANT_INVALID", "message": "variant 必须是对象"}
        )
    unknown = sorted(set(raw) - set(VARIANT_FIELDS) - {"config"})
    if unknown:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "VARIANT_INVALID",
                "message": f"variant 含未知字段：{unknown}（可选 {list(VARIANT_FIELDS)} + config）",
            },
        )
    return dict(raw)


def _preview_config(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    raw = payload.get("config")
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise HTTPException(
            status_code=422, detail={"error": "CONFIG_INVALID", "message": "config 必须是对象"}
        )
    return dict(raw)


def _apply_stateless_ledger(job_request: dict[str, Any], payload: Mapping[str, Any]) -> None:
    """无状态沙盘：把请求里的内联 ``assumption_ledger`` 编译后注入 job 请求（就地修改）。

    端点 ``/no/solve`` 与 CLI ``LocalBackend.solve_no`` 共用本函数，口径不另立。
    ZIP / multipart 通道的标量走查询参数或表单字段，因此这里与 ``_config_overrides`` 一致地
    接受 JSON 字符串（非法 JSON 一律 ``422``，绝不静默忽略）。
    """
    ledger_payload = payload.get("assumption_ledger")
    if ledger_payload is None:
        return
    if isinstance(ledger_payload, str):
        try:
            ledger_payload = json.loads(ledger_payload)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "ASSUMPTION_PAYLOAD_INVALID",
                    "message": f"assumption_ledger 不是合法 JSON：{exc}",
                },
            ) from exc
    if not isinstance(ledger_payload, Mapping):
        raise HTTPException(
            status_code=422,
            detail={"error": "ASSUMPTION_PAYLOAD_INVALID", "message": "assumption_ledger 必须是对象"},
        )
    compilation, ledger_set_id, ledger_hash = _stateless_ledger_compilation(ledger_payload)
    try:
        merged = merge_ledger_with_variant(compilation, None, base_config=job_request.get("config"))
    except AssumptionCompileError as exc:
        raise _compile_error(exc) from exc
    job_request["config"] = merged.config
    if merged.variant:
        job_request["variant"] = merged.variant
    job_request["assumption"] = build_assumption_block(
        assumption_set_id=ledger_set_id,
        version_hash=ledger_hash,
        confirmed=False,
        applied_assumptions=compilation.applied_assumptions,
        merge_conflicts=merged.merge_conflicts,
    )


def assumption_compile_body(payload: Mapping[str, Any]) -> dict[str, Any]:
    """无状态台账编译预览：内联台账 → overlay / config + 逐条留痕（零 DB、零求解）。"""
    compilation, assumption_set_id, version_hash = _stateless_ledger_compilation(payload)
    variant = _preview_variant(payload)
    base_config = _preview_config(payload)
    try:
        merged = merge_ledger_with_variant(compilation, variant, base_config=base_config)
    except AssumptionCompileError as exc:
        raise _compile_error(exc) from exc
    return {
        "ok": True,
        "assumption_set_id": assumption_set_id,
        "assumption_version_hash": version_hash,
        "assumption_set_confirmed": False,
        "variant": merged.variant,
        "config": merged.config,
        "applied_assumptions": [dict(item) for item in compilation.applied_assumptions],
        "merge_conflicts": [dict(item) for item in merged.merge_conflicts],
        "note": "无状态编译预览：未写入工程库、未要求确认、未执行求解",
    }


def tradeoff_presets_body(payload: Mapping[str, Any]) -> dict[str, Any]:
    """三向经营权衡预设（利润优先 / 现金流优先 / 交付韧性优先）；数值槽位必须显式给出。"""
    params = payload.get("params")
    if params is not None and not isinstance(params, Mapping):
        raise HTTPException(
            status_code=422, detail={"error": "PARAMS_INVALID", "message": "params 必须是对象"}
        )
    try:
        presets = tradeoff_presets(params)
        variants = tradeoff_batch_variants(params) if params is not None else []
    except AssumptionCompileError as exc:
        raise _compile_error(exc) from exc
    return {
        "ok": True,
        "presets": presets,
        "variants": variants,
        "note": (
            "预设只组合既有 NoRunConfig 旋钮，不改 NO 内核、不臆造数值；"
            "未给 params 时只返回描述与必填槽位"
        ),
    }


def _raise_assumption_gate(decision: Any) -> None:
    """把门禁判定转成 HTTP 错误（``409 NOT_CONFIRMED`` / ``409 DATA_CHANGED`` / ``422``）。"""
    if not decision.passed:
        raise HTTPException(status_code=decision.status_code, detail=decision.to_dict())


def _not_found(project_id: str, scenario_id: str, assumption_set_id: str) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "error": "ASSUMPTION_SET_NOT_FOUND",
            "project_id": project_id,
            "scenario_id": scenario_id,
            "assumption_set_id": assumption_set_id,
        },
    )


def _plan_from_payload(item: Any, index: int) -> PlanFinancials:
    if not isinstance(item, Mapping):
        raise HTTPException(
            status_code=422,
            detail={"error": "PLAN_INVALID", "message": f"plans[{index}] 必须是对象"},
        )
    unknown = sorted(set(item) - set(_PLAN_FIELDS))
    if unknown:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "PLAN_INVALID",
                "message": f"plans[{index}] 含未知字段：{unknown}（可选 {list(_PLAN_FIELDS)}）",
            },
        )
    if not str(item.get("plan_id") or "").strip():
        raise HTTPException(
            status_code=422,
            detail={"error": "PLAN_INVALID", "message": f"plans[{index}] 缺少 plan_id"},
        )

    numeric: dict[str, float | None] = {}
    for name in _PLAN_NUMERIC_FIELDS:
        value = item.get(name)
        if value is None:
            numeric[name] = None
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise HTTPException(
                status_code=422,
                detail={"error": "PLAN_INVALID", "message": f"plans[{index}].{name} 必须是有限数：{value!r}"},
            )
        numeric[name] = float(value)

    cost_structure = item.get("cost_structure") or {}
    caliber_gaps = item.get("caliber_gaps") or {}
    if not isinstance(cost_structure, Mapping) or not isinstance(caliber_gaps, Mapping):
        raise HTTPException(
            status_code=422,
            detail={
                "error": "PLAN_INVALID",
                "message": f"plans[{index}] 的 cost_structure / caliber_gaps 必须是对象",
            },
        )
    notes = item.get("notes") or ()
    if isinstance(notes, str) or not isinstance(notes, (list, tuple)):
        raise HTTPException(
            status_code=422,
            detail={"error": "PLAN_INVALID", "message": f"plans[{index}].notes 必须是字符串列表"},
        )
    kpi_publishable = item.get("kpi_publishable")
    if kpi_publishable is not None and not isinstance(kpi_publishable, bool):
        raise HTTPException(
            status_code=422,
            detail={"error": "PLAN_INVALID", "message": f"plans[{index}].kpi_publishable 必须是布尔或 null"},
        )

    try:
        return PlanFinancials(
            plan_id=str(item["plan_id"]),
            label=str(item.get("label") or ""),
            cost_structure={str(k): float(v) for k, v in cost_structure.items()},
            caliber_gaps={str(k): str(v) for k, v in caliber_gaps.items()},
            kpi_publishable=kpi_publishable,
            kpi_gate_reason=str(item.get("kpi_gate_reason") or ""),
            notes=tuple(str(note) for note in notes),
            **numeric,
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail={"error": "PLAN_INVALID", "message": f"plans[{index}] 构造失败：{exc}"},
        ) from exc


def _evaluate_gap_payload(payload: Mapping[str, Any], target: Any, *, confirmed: bool) -> dict[str, Any]:
    plans_raw = payload.get("plans")
    if not isinstance(plans_raw, (list, tuple)) or not plans_raw:
        raise HTTPException(
            status_code=422,
            detail={"error": "PLAN_INVALID", "message": "需提供非空 plans（1..N 套已解方案）"},
        )
    plans = [_plan_from_payload(item, index) for index, item in enumerate(plans_raw)]
    try:
        report = evaluate_financial_gap(
            target,
            plans,
            baseline_plan_id=payload.get("baseline_plan_id"),
            on_track_tolerance=float(payload.get("on_track_tolerance") or 0.0),
            at_risk_tolerance=(
                float(payload["at_risk_tolerance"]) if payload.get("at_risk_tolerance") is not None else 0.05
            ),
            assumption_set_confirmed=confirmed,
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422, detail={"error": "GAP_EVALUATION_INVALID", "message": str(exc)}
        ) from exc
    return report.as_dict()


# ---------------------------------------------------------------------------
# 同步业务体（HTTP 端点与 CLI 本地后端共用，避免第二套口径）
# ---------------------------------------------------------------------------


def assumption_validate_body(payload: Mapping[str, Any]) -> dict[str, Any]:
    """无状态沙盘校验：统一 registry 校验 + 版本哈希；不写库、不要求确认。"""
    frames, report = _normalize_or_422(payload)
    return {
        "ok": True,
        "report": report_payload(report),
        "version_hash": compute_assumption_set_hash(frames),
        "frames": _frames_payload(frames),
        "assumption_set_confirmed": False,
        "note": "无状态沙盘校验：未写入工程库、未要求确认",
    }


def assumption_put_body(
    cfg: AppConfig,
    payload: Mapping[str, Any],
    *,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
) -> dict[str, Any]:
    """整集覆盖写入假设集（只写 4.1-2 新增的独立表，不触碰任何既有表列）。"""
    frames, report = _normalize_or_422(payload)
    header = frames["business_assumption_sets"].to_dict(orient="records")[0]
    if str(header["assumption_set_id"]) != assumption_set_id:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "ASSUMPTION_SET_ID_MISMATCH",
                "message": (
                    f"路径 assumption_set_id={assumption_set_id} 与载荷 "
                    f"{header['assumption_set_id']} 不一致"
                ),
            },
        )
    try:
        saved = save_business_assumption_set(
            cfg.project_db, project_id, scenario_id, assumption_set_id, frames=frames
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail={"error": "ASSUMPTION_SCOPE_MISMATCH", "message": str(exc)}
        ) from exc
    decision = evaluate_assumption_gate(cfg.project_db, project_id, scenario_id, assumption_set_id)
    return {
        "ok": True,
        "saved": saved,
        "report": report_payload(report),
        "gate": decision.to_dict(),
    }


def assumption_get_body(
    cfg: AppConfig, *, project_id: str, scenario_id: str, assumption_set_id: str
) -> dict[str, Any]:
    """读取假设集三张表 + 当前版本哈希与门禁判定（不写库）。"""
    try:
        frames = load_assumption_frames(cfg.project_db, project_id, scenario_id, assumption_set_id)
    except KeyError as exc:
        raise _not_found(project_id, scenario_id, assumption_set_id) from exc
    decision = evaluate_assumption_gate(cfg.project_db, project_id, scenario_id, assumption_set_id)
    return {
        "frames": _frames_payload(frames),
        "version_hash": decision.version_hash,
        "gate": decision.to_dict(),
    }


def assumption_confirm_body(
    cfg: AppConfig, *, project_id: str, scenario_id: str, assumption_set_id: str
) -> dict[str, Any]:
    """确认假设集当前版本（存在 ``ERROR`` 时 ``422`` 拒绝，不写确认记录）。"""
    try:
        decision = confirm_assumption_set(cfg.project_db, project_id, scenario_id, assumption_set_id)
    except KeyError as exc:
        raise _not_found(project_id, scenario_id, assumption_set_id) from exc
    _raise_assumption_gate(decision)
    return {"ok": True, "gate": decision.to_dict()}


def assumption_gap_body_stateless(payload: Mapping[str, Any]) -> dict[str, Any]:
    """无状态沙盘 AOP 缺口评估：载荷自带 AOP 目标，零 ``ERROR`` 校验后直接计算。

    输出显式标注 ``assumption_set_confirmed = false``；经营缺口不改写
    ``NoPlanResult.kpi_publishable``，口径残缺只通过 ``gap_publishable`` / ``gap_gate_reason`` 阻断。
    """
    frames, _report = _normalize_or_422(payload)
    target = aop_target_from_frame(frames["aop_targets"])
    body = _evaluate_gap_payload(payload, target, confirmed=False)
    body["version_hash"] = compute_assumption_set_hash(frames)
    return body


def assumption_gap_body_stateful(
    cfg: AppConfig,
    payload: Mapping[str, Any],
    *,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
) -> dict[str, Any]:
    """有状态正式缺口评估：强制校验「版本哈希 + 确认状态」（未确认 / 确认后被改一律 ``409``）。"""
    try:
        frames = load_assumption_frames(cfg.project_db, project_id, scenario_id, assumption_set_id)
    except KeyError as exc:
        raise _not_found(project_id, scenario_id, assumption_set_id) from exc
    decision = evaluate_assumption_gate(cfg.project_db, project_id, scenario_id, assumption_set_id)
    _raise_assumption_gate(decision)
    target = aop_target_from_frame(frames["aop_targets"])
    body = _evaluate_gap_payload(payload, target, confirmed=True)
    body["version_hash"] = decision.version_hash
    body["gate"] = decision.to_dict()
    return body


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------


@router.post("/assumptions/validate")
async def validate_assumption_set(request: Request) -> dict[str, Any]:
    """无状态沙盘校验假设集载荷（统一 registry 校验 + 版本哈希；不写库、不要求确认）。"""
    payload = await _read_optional_json(request)
    return assumption_validate_body(payload)


@router.post("/assumptions/evaluate-gap")
async def evaluate_gap_stateless(request: Request) -> dict[str, Any]:
    """无状态沙盘 AOP 缺口评估（载荷自带 AOP 目标；输出标注 ``assumption_set_confirmed = false``）。"""
    payload = await _read_optional_json(request)
    return assumption_gap_body_stateless(payload)


@router.post("/assumptions/compile")
async def compile_assumption_set(request: Request) -> dict[str, Any]:
    """无状态台账编译预览（内联台账 → overlay / config + 逐条留痕；零 DB、零求解、不要求确认）。"""
    payload = await _read_optional_json(request)
    return assumption_compile_body(payload)


@router.post("/assumptions/tradeoff-presets")
async def get_tradeoff_presets(request: Request) -> dict[str, Any]:
    """三向经营权衡预设（利润优先 / 现金流优先 / 交付韧性优先）；数值槽位缺参 ``422``。"""
    payload = await _read_optional_json(request)
    return tradeoff_presets_body(payload)


@router.put("/assumptions/{assumption_set_id}")
async def put_assumption_set(
    assumption_set_id: str,
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """整集覆盖写入假设集（只写 4.1-2 新增的独立表，不触碰任何既有表列）。"""
    payload = await _read_optional_json(request)
    project_id, scenario_id = _assumption_scope(payload)
    return assumption_put_body(
        cfg, payload, project_id=project_id, scenario_id=scenario_id, assumption_set_id=assumption_set_id
    )


@router.get("/assumptions/{assumption_set_id}")
async def get_assumption_set(
    assumption_set_id: str,
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """读取假设集三张表 + 当前版本哈希与门禁判定（不写库）。"""
    payload = await _read_optional_json(request)
    project_id, scenario_id = _assumption_scope(payload)
    return assumption_get_body(
        cfg, project_id=project_id, scenario_id=scenario_id, assumption_set_id=assumption_set_id
    )


@router.post("/assumptions/{assumption_set_id}/confirm")
async def confirm_assumption_set_endpoint(
    assumption_set_id: str,
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """确认假设集当前版本（存在 ``ERROR`` 时 ``422`` 拒绝，不写确认记录）。"""
    payload = await _read_optional_json(request)
    project_id, scenario_id = _assumption_scope(payload)
    return assumption_confirm_body(
        cfg, project_id=project_id, scenario_id=scenario_id, assumption_set_id=assumption_set_id
    )


@router.post("/assumptions/{assumption_set_id}/evaluate-gap")
async def evaluate_gap_stateful(
    assumption_set_id: str,
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """有状态正式缺口评估：强制校验「版本哈希 + 确认状态」（未确认 / 确认后被改一律 ``409``）。"""
    payload = await _read_optional_json(request)
    project_id, scenario_id = _assumption_scope(payload)
    return assumption_gap_body_stateful(
        cfg, payload, project_id=project_id, scenario_id=scenario_id, assumption_set_id=assumption_set_id
    )


# ---------------------------------------------------------------------------
# Phase 4 / 4.2-1：GFA 候选点一键落库（sites + site_facility_options）
# ---------------------------------------------------------------------------

#: 待补车道错误码（车道一律不自动生成；缺失即显式报错并输出清单）
GFA_LANES_MISSING = "GFA_LANES_MISSING"


def _gfa_scope(payload: Mapping[str, Any]) -> tuple[str, str]:
    project_id = str(payload.get("project_id") or "").strip()
    scenario_id = str(payload.get("scenario_id") or "").strip()
    if not project_id or not scenario_id:
        raise HTTPException(
            status_code=422,
            detail={"error": "SCOPE_REQUIRED", "message": "需同时提供 project_id 与 scenario_id"},
        )
    return project_id, scenario_id


def _gfa_config(payload: Mapping[str, Any]) -> GfaConfig:
    """GFA 配置（缺省取 ``GfaConfig`` 默认值；非法取值 ``422``，不静默兜底）。"""
    raw = payload.get("gfa")
    if raw is None:
        return GfaConfig()
    if not isinstance(raw, Mapping):
        raise HTTPException(
            status_code=422, detail={"error": "GFA_CONFIG_INVALID", "message": "gfa 必须是对象"}
        )
    try:
        return GfaConfig.model_validate(dict(raw))
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail={"error": "GFA_CONFIG_INVALID", "message": str(exc)}
        ) from exc


def _gfa_cost(payload: Mapping[str, Any], key: str) -> float:
    value = payload.get(key)
    if value is None or value == "":
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422, detail={"error": "GFA_COST_INVALID", "message": f"{key} 必须是数值"}
        ) from exc
    if number < 0:
        raise HTTPException(
            status_code=422, detail={"error": "GFA_COST_INVALID", "message": f"{key} 不能为负数"}
        )
    return number


def _prevalidate_facility_options(rows: list[dict[str, Any]], *, planned_sites: pd.DataFrame, bundle: Any) -> Any:
    """按规范字段模型预校验选址属性（外键上下文取**计划写入后**的 sites，避免先写后失败）。"""
    coerced, report = coerce_rows("site_facility_options", rows, apply_defaults=True)
    if not report.blocking:
        fk_report = validate_frame(
            "site_facility_options",
            coerced,
            context={
                "sites": planned_sites,
                "products": bundle.products,
                "transport_lanes": bundle.transport_lanes,
                "production_lines": bundle.production_lines,
            },
        )
        report.extend(
            rebase_table_issues(
                fk_report,
                table_name="site_facility_options",
                row_index_map=report.row_index_map,
                drop_codes=ROW_LEVEL_CODES,
            )
        )
    return report


def _lane_gap_payload(plan: Any) -> dict[str, Any]:
    """车道缺口显式报错块（不生成车道；``blocking_for_no_run`` 提示候选仓暂不可用于 NO 运行）。"""
    missing = [dict(item) for item in plan.missing_lanes]
    if not missing:
        return {
            "lanes_complete": True,
            "error_code": None,
            "message": "GFA 分配隐含的「候选仓 → 客户」车道均已登记",
            "missing_lane_count": 0,
            "missing_lanes": [],
            "blocking_for_no_run": False,
        }
    return {
        "lanes_complete": False,
        "error_code": GFA_LANES_MISSING,
        "message": (
            f"ERROR[{GFA_LANES_MISSING}]：候选仓缺失 {len(missing)} 条「候选仓 → 客户」车道；"
            "本入口绝不自动生成车道与费率，请按 missing_lanes 清单人工登记后重新确认输入版本。"
        ),
        "missing_lane_count": len(missing),
        "missing_lanes": missing,
        "blocking_for_no_run": True,
    }


def gfa_apply_body(
    cfg: AppConfig,
    payload: Mapping[str, Any],
    *,
    project_id: str,
    scenario_id: str,
) -> dict[str, Any]:
    """GFA → NO 一键入口：候选站点与选址属性落库（不写车道、不覆盖已登记行）。

    顺序：运行门禁（零绕过）→ 装载场景 → GFA 求解 → 计划构建 → 规范预校验 → 落库 →
    回读门禁（落库后输入版本必然变化，需重新确认）。
    """
    dry_run = _as_bool(payload.get("dry_run"))

    # 请求形状先校验（422）：与运行门禁无关的非法入参不应先撞门禁
    gfa_cfg = _gfa_config(payload)
    initial_cost = _gfa_cost(payload, "initial_cost")
    closing_cost = _gfa_cost(payload, "closing_cost")
    other_cost_per_day = _gfa_cost(payload, "other_cost_per_day")
    site_timezones = payload.get("site_timezones")
    if site_timezones is not None and not isinstance(site_timezones, Mapping):
        raise HTTPException(
            status_code=422,
            detail={"error": "GFA_SITE_TIMEZONES_INVALID", "message": "site_timezones 必须是 {站点: 时区} 映射"},
        )

    enforce_run_gate(cfg, project_id, scenario_id)

    try:
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    except Exception as exc:  # noqa: BLE001 - 统一按 404 归一
        raise HTTPException(
            status_code=404, detail={"error": "SCENARIO_NOT_FOUND", "message": str(exc)}
        ) from exc
    options_df = load_no_scenario_table(cfg.project_db, project_id, scenario_id, "site_facility_options")

    routing_service = _make_routing_service(
        cfg,
        graphhopper_url=payload.get("graphhopper_url"),
        osrm_url=payload.get("osrm_url"),
    )
    try:
        result = run_greenfield_analysis(bundle, config=gfa_cfg, routing_service=routing_service)
    except RoutingProviderUnavailableError as exc:
        # 用户显式指定真实路网（如 routing_mode="graphhopper"）但服务不可达：
        # fail-closed 返回 503，绝不以球面近似（haversine）返回 200 并写库
        raise HTTPException(
            status_code=503,
            detail={
                "error": "ROUTING_PROVIDER_UNAVAILABLE",
                "message": str(exc),
                "provider": exc.provider,
                "reason": exc.reason,
            },
        ) from exc

    try:
        plan = build_gfa_apply_plan(
            {
                "sites": bundle.sites,
                "site_facility_options": options_df,
                "transport_lanes": bundle.transport_lanes,
            },
            result.to_dict(),
            site_timezone=payload.get("site_timezone"),
            site_timezones=site_timezones,
            initial_cost=initial_cost,
            closing_cost=closing_cost,
            other_cost_per_day=other_cost_per_day,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail={"error": "GFA_APPLY_INVALID", "message": str(exc)}
        ) from exc

    gfa_block = {
        "mode": result.mode,
        "solver_name": result.solver_name,
        "solver_status": result.solver_status,
        "routing_provider": result.routing_provider,
        "elapsed_seconds": result.elapsed_seconds,
        "summary": result.summary,
        "facilities": result.facilities,
        "notes": list(result.notes),
        "degradation_warning": result.degradation_warning,
    }

    if plan.timezone_missing_site_ids:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "GFA_SITE_TIMEZONE_REQUIRED",
                "message": (
                    "候选站点缺少 timezone（规范必填字段），且无法从所服务客户继承；"
                    "请显式提供 site_timezone 或 site_timezones 后重试"
                ),
                "site_ids": list(plan.timezone_missing_site_ids),
                "plan": plan.as_dict(),
            },
        )

    body: dict[str, Any] = {
        "ok": True,
        "project_id": project_id,
        "scenario_id": scenario_id,
        "dry_run": dry_run,
        "applied": False,
        "gfa": gfa_block,
        "degradation_warning": result.degradation_warning,
        "plan": plan.as_dict(),
        "lane_gap": _lane_gap_payload(plan),
        "writes": {},
    }

    if plan.new_sites.empty and plan.new_facility_options.empty:
        body["note"] = "GFA 未产生新的候选站点（或候选均已登记），本次无需落库"
        body["next_steps"] = ["如需新增候选仓，请调整 GFA 配置后重试"]
        return body

    # 写入前规范校验（任一表存在 ERROR 即整批拒绝，不写任何表）
    if not plan.new_sites.empty:
        pre_sites = update_scenario_table_in_db(
            cfg.project_db,
            project_id,
            scenario_id,
            "sites",
            list(plan.sites_rows),
            dry_run=True,
            write_back_csv=False,
        )
        if not pre_sites.get("valid"):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "GFA_APPLY_VALIDATION_ERROR",
                    "table": "sites",
                    "message": "候选站点未通过规范校验，未写入任何表",
                    "errors": pre_sites.get("errors"),
                    "report": pre_sites.get("report"),
                },
            )
    if not plan.new_facility_options.empty:
        planned_sites = pd.DataFrame(list(plan.sites_rows)) if plan.sites_rows else bundle.sites
        options_report = _prevalidate_facility_options(
            list(plan.facility_option_rows), planned_sites=planned_sites, bundle=bundle
        )
        if options_report.blocking:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "GFA_APPLY_VALIDATION_ERROR",
                    "table": "site_facility_options",
                    "message": "选址属性未通过规范校验，未写入任何表",
                    "errors": options_report.error_messages(),
                    "report": report_payload(options_report),
                },
            )

    if dry_run:
        body["note"] = "dry_run：仅输出计划、待补车道清单与规范校验结果，未写入工程库"
        body["next_steps"] = ["确认无误后以 dry_run=false 正式落库"]
        return body

    writes: dict[str, Any] = {}
    if not plan.new_sites.empty:
        saved_sites = update_scenario_table_in_db(
            cfg.project_db,
            project_id,
            scenario_id,
            "sites",
            list(plan.sites_rows),
            dry_run=False,
            write_back_csv=False,
        )
        if not saved_sites.get("valid"):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "GFA_APPLY_VALIDATION_ERROR",
                    "table": "sites",
                    "message": "候选站点写入前校验未通过，未写入任何表",
                    "errors": saved_sites.get("errors"),
                    "report": saved_sites.get("report"),
                },
            )
        writes["sites"] = saved_sites
    if not plan.new_facility_options.empty:
        saved_options = update_no_scenario_table_in_db(
            cfg.project_db,
            project_id,
            scenario_id,
            "site_facility_options",
            list(plan.facility_option_rows),
            dry_run=False,
        )
        if not saved_options.get("valid"):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "GFA_APPLY_VALIDATION_ERROR",
                    "table": "site_facility_options",
                    "message": "选址属性写入失败；sites 已落库，请核对后重试（幂等：已登记行不会被覆盖）",
                    "partial_write": {"sites": bool(writes.get("sites"))},
                    "errors": saved_options.get("errors"),
                    "report": saved_options.get("report"),
                },
            )
        writes["site_facility_options"] = saved_options

    after = evaluate_run_gate(cfg.project_db, project_id, scenario_id)
    body["applied"] = True
    body["writes"] = writes
    body["run_gate_after"] = after.to_dict()
    body["requires_reconfirm"] = after.reason_code != "OK"
    steps = [
        "落库后输入版本已变化：请重新确认情景输入版本后再运行 NO（confirm_scenario_inputs）",
    ]
    if not plan.lanes_complete:
        steps.insert(
            0,
            f"按 lane_gap.missing_lanes 人工补齐 {len(plan.missing_lanes)} 条车道（费率与车型须人工登记）",
        )
    body["next_steps"] = steps
    return body


@router.post("/gfa/apply")
async def apply_gfa_candidates(
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """GFA 候选点一键写入候选站点与选址属性（不写车道；``dry_run=true`` 只出计划与待补清单）。"""
    payload = await _read_optional_json(request)
    project_id, scenario_id = _gfa_scope(payload)
    return gfa_apply_body(cfg, payload, project_id=project_id, scenario_id=scenario_id)


# ---------------------------------------------------------------------------
# Phase 4 / 4.2-2：NO → DES 一键压测（显式 overlay，fail-closed）+ job → AOP 缺口闭环
# ---------------------------------------------------------------------------

#: 4.2-2 方案规格字段（每项引用已解 NO job，可选附带 DES job；未知字段 fail-closed）
GAP_PLAN_SPEC_FIELDS: tuple[str, ...] = ("no_job_id", "des_job_id", "iteration", "plan_id", "label")


def _strict_int(payload: Mapping[str, Any], key: str, *, error_code: str, minimum: int = 1) -> int | None:
    raw = payload.get(key)
    if raw in (None, ""):
        return None
    if isinstance(raw, bool):
        raise HTTPException(
            status_code=422, detail={"error": error_code, "message": f"{key} 必须是整数：{raw!r}"}
        )
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422, detail={"error": error_code, "message": f"{key} 必须是整数：{raw!r}"}
        ) from exc
    if value < minimum:
        raise HTTPException(
            status_code=422,
            detail={"error": error_code, "message": f"{key} 必须是不小于 {minimum} 的整数：{value}"},
        )
    return value


def _job_input_scope(input_spec: Mapping[str, Any]) -> tuple[str, str] | None:
    """有状态输入返回 ``(project_id, scenario_id)``；无状态（case_dir）返回 ``None``。"""
    if input_spec.get("db_path") and input_spec.get("project_id") and input_spec.get("scenario_id"):
        return str(input_spec["project_id"]), str(input_spec["scenario_id"])
    return None


def _des_from_no_plan(
    cfg: AppConfig,
    payload: Mapping[str, Any],
    coordinator: HeadlessJobCoordinator,
) -> dict[str, Any]:
    """NO → DES 一键压测的前置装配：校验否已解 → 门禁 → 装载输入 → overlay 预校验。

    只做确定性校验与 overlay 构建，**不提交任务**（``dry_run`` 与正式提交共用同一段逻辑）。
    """
    no_job_id = str(payload.get("no_job_id") or "").strip()
    if not no_job_id:
        raise HTTPException(
            status_code=422,
            detail={"error": "NO_JOB_ID_REQUIRED", "message": "需提供 no_job_id（已解 NO 任务）"},
        )
    iteration = _strict_int(payload, "iteration", error_code="DES_FROM_NO_INVALID")
    des_overrides = _des_config_overrides(payload)

    row = coordinator.get_job(no_job_id)
    if row is None:
        raise HTTPException(
            status_code=404, detail={"error": "JOB_NOT_FOUND", "job_id": no_job_id}
        )
    job_type = str(row.get("job_type") or "")
    if job_type != "NO_SOLVE":
        raise HTTPException(
            status_code=422,
            detail={
                "error": "NO_JOB_TYPE_INVALID",
                "message": f"des/from-no 仅接受 NO_SOLVE 任务，实际 job_type={job_type}（{no_job_id}）",
                "job_id": no_job_id,
                "job_type": job_type,
            },
        )
    job_status = str(row.get("status") or "")
    if job_status != "SUCCEEDED":
        raise HTTPException(
            status_code=409,
            detail={
                "error": "NO_JOB_NOT_SUCCEEDED",
                "message": f"NO 任务未成功结束（status={job_status}），无法桥接 DES 压测",
                "job_id": no_job_id,
                "status": job_status,
                "error_code": row.get("error_code"),
            },
        )
    job_dir = Path(str(row["artifact_dir"]))
    result = _read_json(job_dir / RESULT_FILENAME) or {}
    solve_status = str(result.get("solve_status") or (result.get("summary") or {}).get("status") or "")
    if str(result.get("status") or "") != "SUCCEEDED" or solve_status not in ("OPTIMAL", "FEASIBLE"):
        raise HTTPException(
            status_code=409,
            detail={
                "error": "NO_JOB_NOT_SOLVED",
                "message": (
                    f"NO 任务未产出已解方案（solve_status={solve_status or '未知'}）："
                    "只有 OPTIMAL / FEASIBLE 的已解 NO 方案才能桥接 DES 压测"
                ),
                "job_id": no_job_id,
                "solve_status": solve_status,
            },
        )

    no_request = _read_json(job_dir / REQUEST_FILENAME) or {}
    input_spec = dict(no_request.get("input") or {})
    if not input_spec:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "NO_JOB_REQUEST_MISSING",
                "message": f"NO 任务 {no_job_id} 缺少 request.json 输入规格，无法复用同一输入",
            },
        )
    scope = _job_input_scope(input_spec)
    if scope is not None:
        # 有状态输入：再次走 P3.3 运行硬门禁（零绕过；NO 求解后输入版本可能被改）
        enforce_run_gate(cfg, scope[0], scope[1])
    else:
        case_dir = input_spec.get("case_dir")
        if not case_dir or not Path(str(case_dir)).is_dir():
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "INPUT_NOT_FOUND",
                    "message": f"NO 任务输入案例目录不存在：{case_dir}",
                },
            )

    try:
        bundle, source = load_input_bundle(input_spec)
    except JobExecutionError as exc:
        raise HTTPException(
            status_code=422, detail={"error": exc.error_code, "message": exc.message}
        ) from exc

    applied_variant: dict[str, Any] | None = None
    try:
        view: Any = bundle
        if no_request.get("variant"):
            no_config = build_no_config(no_request.get("config"))
            extra = resolve_extra_frames(input_spec, source)
            extra, applied_variant = apply_variant_overlay(
                bundle, extra, no_request.get("variant"), config=no_config
            )
            view = BundleView(bundle, extra)
    except JobExecutionError as exc:
        raise HTTPException(
            status_code=422, detail={"error": exc.error_code, "message": exc.message}
        ) from exc
    except InputMaterializeError as exc:
        raise HTTPException(
            status_code=422, detail={"error": "VARIANT_INVALID", "message": str(exc)}
        ) from exc

    if iteration is not None:
        pool = (result.get("summary") or {}).get("solution_pool") or []
        pool_iterations = [
            int(item.get("iteration")) for item in pool if isinstance(item, Mapping) and "iteration" in item
        ]
        if iteration not in pool_iterations:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "NO_POOL_ITERATION_NOT_FOUND",
                    "message": (
                        f"NO 任务 {no_job_id} 的解池中没有 iteration={iteration}"
                        f"（可选：{pool_iterations or '无（未开启 solution_pool_size>1）'}）；"
                        "请省略 iteration 使用最优解"
                    ),
                    "job_id": no_job_id,
                    "iteration": iteration,
                    "pool_iterations": pool_iterations,
                },
            )

    try:
        no_tables = load_no_result_tables(job_dir, iteration=iteration)
        overlay = build_des_overlay(
            view.sites,
            site_facility_options=getattr(view, "site_facility_options", None),
            no_result_tables=no_tables,
            iteration=iteration,
        )
        prepared = prepare_des_with_overlay(view, overlay)
    except DesBridgeError as exc:
        raise HTTPException(status_code=422, detail=exc.to_dict()) from exc

    des_request: dict[str, Any] = {
        "job_type": "DES_STRESS",
        "input": input_spec,
        "des_config": des_overrides,
        "des_overlay_source": {
            "no_job_id": no_job_id,
            "no_job_dir": str(job_dir),
            "iteration": iteration,
        },
    }
    if no_request.get("variant"):
        des_request["variant"] = no_request.get("variant")
        des_request["config"] = dict(no_request.get("config") or {})

    return {
        "no_job_id": no_job_id,
        "no_job_dir": str(job_dir),
        "iteration": iteration,
        "des_config": des_overrides,
        "input_spec": input_spec,
        "variant": applied_variant,
        "overlay": prepared.overlay.as_dict(),
        "filter": prepared.filter_trace,
        "validation": prepared.validation,
        "job_request": des_request,
    }


def des_from_no_submit(
    cfg: AppConfig,
    payload: Mapping[str, Any],
    *,
    coordinator: HeadlessJobCoordinator,
    notifier: WebhookNotifier | None = None,
    wait: bool | None = None,
    idempotency_key: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """NO → DES 一键压测同步业务体（HTTP 端点与 CLI 本地后端共用，口径唯一）。

    * ``dry_run=true``：只输出显式 overlay、过滤留痕与网络校验结果（不提交任务）；
    * ``wait=true``（``sync=true``）阻塞等待到终态并返回完整结果（非 ``SUCCEEDED`` → 409）；
    * 缺省异步：返回 202 + ``job_id``。
    """
    plan = _des_from_no_plan(cfg, payload, coordinator)
    des_overlay_payload = {
        "overlay": plan["overlay"],
        "filter": plan["filter"],
        "validation": plan["validation"],
        "des_config": plan["des_config"],
        "variant": plan["variant"],
    }
    if _as_bool(payload.get("dry_run")):
        return 200, {
            "ok": True,
            "dry_run": True,
            "no_job_id": plan["no_job_id"],
            "iteration": plan["iteration"],
            **des_overlay_payload,
            "note": "dry_run：仅输出 NO→DES 显式 overlay、过滤留痕与网络校验结果，未提交 DES 任务",
            "next_steps": ["确认 overlay 与校验无误后以 dry_run=false（缺省）提交一键 DES 压测"],
        }

    should_wait = _as_bool(payload.get("sync")) if wait is None else bool(wait)
    timeout_seconds = payload.get("timeout_seconds")
    max_threads = payload.get("max_threads")
    row = coordinator.submit_job(
        plan["job_request"],
        job_type="DES_STRESS",
        idempotency_key=idempotency_key,
        timeout_seconds=None if timeout_seconds is None else float(timeout_seconds),
        max_threads=None if max_threads is None else int(max_threads),
    )
    job_id = str(row["job_id"])
    if row.get("created"):
        _register_webhook(notifier, job_id, _resolve_webhook(payload))

    if not should_wait:
        return 202, {
            "job_id": job_id,
            "status": row["status"],
            "created": bool(row.get("created")),
            "idempotency_key": idempotency_key,
            "no_job_id": plan["no_job_id"],
            "iteration": plan["iteration"],
            "overlay": plan["overlay"],
            "validation": plan["validation"],
            "links": _job_links(job_id),
        }

    wait_seconds = float(timeout_seconds) + 60.0 if timeout_seconds else 3600.0
    final = coordinator.wait_for(job_id, timeout_seconds=wait_seconds)
    body = _result_response(final, include_tables=False)
    if str(final["status"]) != "SUCCEEDED":
        # 4.4 卫生修复：与 /no/solve 同因（job 行含 datetime 列），统一走 jsonable_encoder
        return 409, jsonable_encoder({"error": f"JOB_{final['status']}", **body})
    return 200, body


@router.post("/des/from-no")
async def des_stress_from_no(
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
    notifier: WebhookNotifier | None = Depends(get_notifier),
) -> Any:
    """对已解 NO 方案一键发起 DES 压测（NO 开闭决策 → 显式 overlay → 过滤站点后编译）。

    复用 3.3 的 DES 压测与 ``HeadlessJobCoordinator`` 子进程机制；产出 OTIF P10/P50/P90、
    TTR 与 ``run_manifest.json``（+ ``des_overlay.json`` 审计产物）；站点开闭过滤、车道缺失、
    需求不可达、网络不连通一律显式 fail-closed（``422``，绝不自动生成车道或臆造运价）。
    """
    payload = await _read_optional_json(request)
    idempotency_key = _idempotency_key(request, payload)
    status_code, body = des_from_no_submit(
        cfg,
        payload,
        coordinator=coordinator,
        notifier=notifier,
        idempotency_key=idempotency_key,
    )
    if status_code == 200:
        return body
    return JSONResponse(status_code=status_code, content=body)


def _gap_job_resolver(coordinator: HeadlessJobCoordinator) -> Any:
    def _resolve(job_id: str) -> tuple[Mapping[str, Any], Path]:
        row = coordinator.get_job(job_id)
        if row is None:
            raise HTTPException(
                status_code=404, detail={"error": "JOB_NOT_FOUND", "job_id": job_id}
            )
        return row, Path(str(row["artifact_dir"]))

    return _resolve


def _ensure_gap_plan_scope(
    plans_raw: Any,
    *,
    project_id: str,
    scenario_id: str,
    coordinator: HeadlessJobCoordinator,
) -> None:
    """有状态缺口评估：方案引用的 NO job 必须来自同一工程 / 情景的工程库输入（防张冠李戴）。"""
    if not isinstance(plans_raw, (list, tuple)):
        return
    for index, item in enumerate(plans_raw):
        if not isinstance(item, Mapping):
            continue
        no_job_id = str(item.get("no_job_id") or "").strip()
        if not no_job_id:
            continue
        row = coordinator.get_job(no_job_id)
        if row is None:
            continue  # 交由适配层统一报 404
        request_payload = _read_json(Path(str(row["artifact_dir"])) / REQUEST_FILENAME) or {}
        spec = request_payload.get("input") or {}
        scope = _job_input_scope(spec) if isinstance(spec, Mapping) else None
        if scope is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "PLAN_SCOPE_MISMATCH",
                    "message": (
                        f"plans[{index}] 引用的 NO job {no_job_id} 不是有状态工程库输入，"
                        "不能用于有状态缺口评估（请改用无状态沙盘入口）"
                    ),
                    "job_id": no_job_id,
                },
            )
        if scope != (project_id, scenario_id):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "PLAN_SCOPE_MISMATCH",
                    "message": (
                        f"plans[{index}] 引用的 NO job {no_job_id} 属于 {scope[0]}/{scope[1]}，"
                        f"与当前 {project_id}/{scenario_id} 不一致"
                    ),
                    "job_id": no_job_id,
                },
            )


def _gap_from_jobs_payload(
    payload: Mapping[str, Any],
    target: Any,
    *,
    confirmed: bool,
    coordinator: HeadlessJobCoordinator,
) -> dict[str, Any]:
    """job 规格（NO job +/- DES job）→ PlanFinancials → evaluate_financial_gap（复用 4.1-1 口径）。"""
    plans_raw = payload.get("plans")
    try:
        plans, sources, warnings = build_gap_inputs_from_jobs(
            plans_raw, resolve_job_dir=_gap_job_resolver(coordinator)
        )
        report = evaluate_financial_gap(
            target,
            plans,
            baseline_plan_id=payload.get("baseline_plan_id"),
            on_track_tolerance=float(payload.get("on_track_tolerance") or 0.0),
            at_risk_tolerance=(
                float(payload["at_risk_tolerance"])
                if payload.get("at_risk_tolerance") is not None
                else 0.05
            ),
            assumption_set_confirmed=confirmed,
        )
    except JobFinancialsError as exc:
        raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
    except HTTPException:
        raise
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422, detail={"error": "GAP_EVALUATION_INVALID", "message": str(exc)}
        ) from exc
    body = report.as_dict()
    body["plans"] = [plan_financials_payload(plan) for plan in plans]
    body["plan_sources"] = sources
    if warnings:
        body["warnings"] = list(warnings)
    return body


def assumption_gap_from_jobs_body_stateless(
    payload: Mapping[str, Any], *, coordinator: HeadlessJobCoordinator
) -> dict[str, Any]:
    """无状态沙盘 AOP 缺口评估（方案由已解 NO job / 附带 DES job 提供）。

    输出显式标注 ``assumption_set_confirmed = false``；经营缺口绝不改写 ``kpi_publishable``，
    口径残缺只走 ``gap_publishable`` / ``gap_gate_reason``。
    """
    frames, _report = _normalize_or_422(payload)
    target = aop_target_from_frame(frames["aop_targets"])
    body = _gap_from_jobs_payload(payload, target, confirmed=False, coordinator=coordinator)
    body["version_hash"] = compute_assumption_set_hash(frames)
    return body


def assumption_gap_from_jobs_body_stateful(
    cfg: AppConfig,
    payload: Mapping[str, Any],
    *,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
    coordinator: HeadlessJobCoordinator,
) -> dict[str, Any]:
    """有状态正式缺口评估（方案来自 job）：强制「版本哈希 + 确认状态」门禁（零绕过）。"""
    try:
        frames = load_assumption_frames(cfg.project_db, project_id, scenario_id, assumption_set_id)
    except KeyError as exc:
        raise _not_found(project_id, scenario_id, assumption_set_id) from exc
    decision = evaluate_assumption_gate(cfg.project_db, project_id, scenario_id, assumption_set_id)
    _raise_assumption_gate(decision)
    _ensure_gap_plan_scope(
        payload.get("plans"), project_id=project_id, scenario_id=scenario_id, coordinator=coordinator
    )
    target = aop_target_from_frame(frames["aop_targets"])
    body = _gap_from_jobs_payload(payload, target, confirmed=True, coordinator=coordinator)
    body["version_hash"] = decision.version_hash
    body["gate"] = decision.to_dict()
    return body


@router.post("/assumptions/evaluate-gap-from-jobs")
async def evaluate_gap_from_jobs_stateless(
    request: Request,
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> dict[str, Any]:
    """无状态沙盘 AOP 缺口评估（方案 = 已解 NO job 快照，可选附带 DES job 提供 OTIF 口径）。"""
    payload = await _read_optional_json(request)
    return assumption_gap_from_jobs_body_stateless(payload, coordinator=coordinator)


@router.post("/assumptions/{assumption_set_id}/evaluate-gap-from-jobs")
async def evaluate_gap_from_jobs_stateful(
    assumption_set_id: str,
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> dict[str, Any]:
    """有状态正式缺口评估（方案来自 job）：未确认 / 确认后被改一律 ``409``。"""
    payload = await _read_optional_json(request)
    project_id, scenario_id = _assumption_scope(payload)
    return assumption_gap_from_jobs_body_stateful(
        cfg,
        payload,
        project_id=project_id,
        scenario_id=scenario_id,
        assumption_set_id=assumption_set_id,
        coordinator=coordinator,
    )


# ---------------------------------------------------------------------------
# Phase 4 / 4.3：分权式 AI 质询 + 高管决策简报（零 DDL：纯计算 + 产物导出）
# ---------------------------------------------------------------------------

#: 简报导出格式白名单
BRIEF_FORMATS: tuple[str, ...] = ("json", "html", "xlsx")


def _executive_gap_report(payload: Mapping[str, Any]) -> dict[str, Any]:
    gap_report = payload.get("gap_report")
    if not isinstance(gap_report, Mapping):
        raise HTTPException(
            status_code=422,
            detail={
                "error": "EXECUTIVE_GAP_REPORT_REQUIRED",
                "message": (
                    "需提供 gap_report（显式缺口报告，可取自 /assumptions/evaluate-gap-from-jobs 的返回体）"
                ),
            },
        )
    return dict(gap_report)


def _executive_optional_mapping(payload: Mapping[str, Any], key: str) -> dict[str, Any] | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise HTTPException(
            status_code=422,
            detail={"error": "EXECUTIVE_PAYLOAD_INVALID", "message": f"{key} 必须是对象"},
        )
    return dict(value)


def _executive_plans(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    value = payload.get("plans")
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise HTTPException(
            status_code=422,
            detail={"error": "EXECUTIVE_PAYLOAD_INVALID", "message": "plans 必须是数组"},
        )
    plans: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "EXECUTIVE_PAYLOAD_INVALID",
                    "message": f"plans[{index}] 必须是对象",
                },
            )
        plans.append(dict(item))
    return plans


def _executive_review_or_422(evidence: Mapping[str, Any], thresholds: Any) -> Any:
    try:
        return run_executive_governance_review(evidence, thresholds=thresholds)
    except ExecutiveGovernanceError as exc:
        raise HTTPException(status_code=422, detail=exc.to_dict()) from exc


def _stateless_executive_evidence(payload: Mapping[str, Any]) -> dict[str, Any]:
    """无状态沙盘证据：显式缺口报告 + 可选台账 / 方案证据；假设确认态一律强制为未确认。"""
    assumption = _executive_optional_mapping(payload, "assumption")
    if assumption is not None:
        assumption["confirmed"] = False
    return {
        "gap_report": _executive_gap_report(payload),
        "plans": _executive_plans(payload),
        "assumption": assumption,
        "plan_evidence": _executive_optional_mapping(payload, "plan_evidence"),
    }


def _stateful_executive_inputs(
    cfg: AppConfig,
    payload: Mapping[str, Any],
    *,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
    coordinator: HeadlessJobCoordinator,
) -> tuple[dict[str, Any], dict[str, Any], Any, dict[str, Any], dict[str, Any]]:
    """有状态正式口径：过假设集确认门禁 → job 闭环缺口 → 方案级证据（含 DES 压测与台账留痕）。"""
    try:
        frames = load_assumption_frames(cfg.project_db, project_id, scenario_id, assumption_set_id)
    except KeyError as exc:
        raise _not_found(project_id, scenario_id, assumption_set_id) from exc
    decision = evaluate_assumption_gate(cfg.project_db, project_id, scenario_id, assumption_set_id)
    _raise_assumption_gate(decision)
    _ensure_gap_plan_scope(
        payload.get("plans"), project_id=project_id, scenario_id=scenario_id, coordinator=coordinator
    )
    target = aop_target_from_frame(frames["aop_targets"])
    gap_body = _gap_from_jobs_payload(payload, target, confirmed=True, coordinator=coordinator)
    try:
        plan_evidence = build_plan_evidence_from_jobs(
            gap_body["plan_sources"], resolve_job_dir=_gap_job_resolver(coordinator)
        )
    except JobFinancialsError as exc:
        raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
    header = frames["business_assumption_sets"].to_dict(orient="records")[0]
    compilation = _compile_or_422(frames)
    ledger_block = {
        "assumption_set_id": assumption_set_id,
        "name": str(header.get("name") or ""),
        "version_hash": decision.version_hash,
        "confirmed": True,
        "applied_assumptions": [dict(item) for item in compilation.applied_assumptions],
        "merge_conflicts": [],
    }
    assumption = merge_assumption_evidence(ledger_block, plan_evidence) or ledger_block
    evidence = {
        "gap_report": gap_body,
        "plans": list(gap_body.get("plans") or []),
        "assumption": assumption,
        "plan_evidence": plan_evidence,
    }
    return evidence, gap_body, decision, plan_evidence, assumption


def executive_review_body_stateless(payload: Mapping[str, Any]) -> dict[str, Any]:
    """无状态沙盘高管质询：显式缺口报告 → 四角色分权质询（强制草稿态）。"""
    evidence = _stateless_executive_evidence(payload)
    packet = _executive_review_or_422(evidence, payload.get("thresholds"))
    body = packet.model_dump()
    body["draft"] = True
    body["assumption_set_confirmed"] = False
    body["source_assumption_confirmed"] = bool(evidence["gap_report"].get("assumption_set_confirmed"))
    return body


def executive_review_body_stateful(
    cfg: AppConfig,
    payload: Mapping[str, Any],
    *,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
    coordinator: HeadlessJobCoordinator,
) -> dict[str, Any]:
    """有状态正式高管质询：假设集确认门禁 + job 闭环证据 → 四角色分权质询。"""
    evidence, _gap_body, decision, _plan_evidence, _assumption = _stateful_executive_inputs(
        cfg,
        payload,
        project_id=project_id,
        scenario_id=scenario_id,
        assumption_set_id=assumption_set_id,
        coordinator=coordinator,
    )
    packet = _executive_review_or_422(evidence, payload.get("thresholds"))
    body = packet.model_dump()
    body["assumption_set_id"] = assumption_set_id
    body["version_hash"] = decision.version_hash
    body["gate"] = decision.to_dict()
    return body


def _brief_format(payload: Mapping[str, Any]) -> str:
    fmt = str(payload.get("fmt") or "json").strip().lower()
    if fmt not in BRIEF_FORMATS:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "BRIEF_FORMAT_INVALID",
                "message": f"fmt 必须是 {list(BRIEF_FORMATS)} 之一：{fmt}",
            },
        )
    return fmt


def _brief_or_422(gap_report: Mapping[str, Any], **kwargs: Any) -> Any:
    try:
        return build_executive_brief(gap_report, **kwargs)
    except ExecutiveBriefError as exc:
        raise HTTPException(status_code=422, detail=exc.to_dict()) from exc


def _brief_response(cfg: AppConfig, brief: Any, *, fmt: str, extra: Mapping[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "brief": brief.as_dict(),
        "draft": brief.draft,
        "assumption_set_confirmed": brief.assumption_set_confirmed,
        "fmt": fmt,
        "artifacts": [],
    }
    body.update(dict(extra))
    if fmt == "json":
        return body
    out_dir = Path(cfg.exports_dir) / "briefs"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"executive_brief_{uuid.uuid4().hex[:8]}"
    if fmt == "html":
        html_text = render_executive_brief_html(brief)
        path = out_dir / f"{stem}.html"
        path.write_text(html_text, encoding="utf-8")
        body["html"] = html_text
        body["artifacts"].append(
            {"format": "html", "path": str(path), "bytes": len(html_text.encode("utf-8"))}
        )
    else:
        path = write_executive_brief_xlsx(brief, out_dir / f"{stem}.xlsx")
        body["artifacts"].append(
            {"format": "xlsx", "path": str(path), "bytes": path.stat().st_size}
        )
    return body


def executive_brief_body_stateless(cfg: AppConfig, payload: Mapping[str, Any]) -> dict[str, Any]:
    """无状态沙盘高管决策简报：显式缺口报告 → 质询 → 简报（强制草稿态）。"""
    fmt = _brief_format(payload)
    evidence = _stateless_executive_evidence(payload)
    packet = _executive_review_or_422(evidence, payload.get("thresholds"))
    brief = _brief_or_422(
        evidence["gap_report"],
        plans=evidence["plans"],
        assumption=evidence["assumption"],
        plan_evidence=evidence["plan_evidence"],
        governance=packet.model_dump(),
        title=str(payload.get("title") or "高管决策简报（沙盘草稿）"),
        forced_draft=True,
    )
    return _brief_response(cfg, brief, fmt=fmt, extra={"governance_review_id": packet.review_id})


def executive_brief_body_stateful(
    cfg: AppConfig,
    payload: Mapping[str, Any],
    *,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
    coordinator: HeadlessJobCoordinator,
) -> dict[str, Any]:
    """有状态正式高管决策简报：假设集确认门禁 + job 闭环 → 质询 → 简报（可导出 HTML / Excel）。"""
    fmt = _brief_format(payload)
    evidence, gap_body, decision, plan_evidence, assumption = _stateful_executive_inputs(
        cfg,
        payload,
        project_id=project_id,
        scenario_id=scenario_id,
        assumption_set_id=assumption_set_id,
        coordinator=coordinator,
    )
    packet = _executive_review_or_422(evidence, payload.get("thresholds"))
    brief = _brief_or_422(
        gap_body,
        plans=list(gap_body.get("plans") or []),
        assumption=assumption,
        plan_evidence=plan_evidence,
        governance=packet.model_dump(),
        title=str(payload.get("title") or "高管决策简报"),
        plan_sources=list(gap_body.get("plan_sources") or []),
    )
    return _brief_response(
        cfg,
        brief,
        fmt=fmt,
        extra={
            "assumption_set_id": assumption_set_id,
            "version_hash": decision.version_hash,
            "gate": decision.to_dict(),
            "governance_review_id": packet.review_id,
        },
    )


@router.post("/governance/executive-review")
async def executive_review_stateless(request: Request) -> dict[str, Any]:
    """无状态沙盘高管分权质询（显式缺口报告；输出强制 ``assumption_set_confirmed = false``）。"""
    payload = await _read_optional_json(request)
    return executive_review_body_stateless(payload)


@router.post("/assumptions/{assumption_set_id}/executive-review")
async def executive_review_stateful(
    assumption_set_id: str,
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> dict[str, Any]:
    """有状态正式高管分权质询（job 闭环）：未确认 / 确认后被改一律 ``409``。"""
    payload = await _read_optional_json(request)
    project_id, scenario_id = _assumption_scope(payload)
    return executive_review_body_stateful(
        cfg,
        payload,
        project_id=project_id,
        scenario_id=scenario_id,
        assumption_set_id=assumption_set_id,
        coordinator=coordinator,
    )


@router.post("/briefs/executive")
async def executive_brief_stateless(
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """无状态沙盘高管决策简报（``fmt=json|html|xlsx``；输出强制草稿态）。"""
    payload = await _read_optional_json(request)
    return executive_brief_body_stateless(cfg, payload)


@router.post("/assumptions/{assumption_set_id}/briefs/executive")
async def executive_brief_stateful(
    assumption_set_id: str,
    request: Request,
    cfg: AppConfig = Depends(get_app_config),
    coordinator: HeadlessJobCoordinator = Depends(get_coordinator),
) -> dict[str, Any]:
    """有状态正式高管决策简报（job 闭环；``fmt=json|html|xlsx``；强制假设集确认门禁）。"""
    payload = await _read_optional_json(request)
    project_id, scenario_id = _assumption_scope(payload)
    return executive_brief_body_stateful(
        cfg,
        payload,
        project_id=project_id,
        scenario_id=scenario_id,
        assumption_set_id=assumption_set_id,
        coordinator=coordinator,
    )


# ---------------------------------------------------------------------------
# Phase 4 / 4.4：已导出简报文件只读下载（白名单文件名；不写库、不列目录）
# ---------------------------------------------------------------------------

#: 简报产物文件名白名单（与 ``_brief_response`` 的命名口径一致）
BRIEF_FILE_PATTERN = re.compile(r"^executive_brief_[0-9a-f]{8}\.(?:html|xlsx)$")


@router.get("/briefs/download")
def download_executive_brief(
    file: str = Query(..., description="已导出简报文件名（executive_brief_<8位hex>.html|xlsx）"),
    cfg: AppConfig = Depends(get_app_config),
) -> Any:
    """只读下载 ``exports_dir/briefs`` 下已导出的高管决策简报（白名单文件名，零写库）。"""
    name = str(file or "").strip()
    if not BRIEF_FILE_PATTERN.match(name):
        raise HTTPException(
            status_code=422,
            detail={"error": "BRIEF_FILE_INVALID", "message": "文件名不在简报白名单内"},
        )
    base = (Path(cfg.exports_dir) / "briefs").resolve()
    path = (base / name).resolve()
    if path.parent != base or not path.is_file():
        raise HTTPException(
            status_code=404,
            detail={"error": "BRIEF_FILE_NOT_FOUND", "message": "未找到已导出的简报文件"},
        )
    media_type = (
        "text/html; charset=utf-8"
        if name.endswith(".html")
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return FileResponse(path, media_type=media_type, filename=name)
