"""Phase 3 / 3.3：标准 MCP Server（零第三方依赖，JSON-RPC 2.0 over stdio）。

启动：``python -m engine.headless.mcp_server``（可选 ``--mode local|remote``、
``--server`` / ``--token`` / ``--runs-dir`` / ``--project-db``；也可用环境变量
``ANYLO_MCP_MODE`` / ``ANYLO_SERVER_URL`` / ``ANYLO_API_TOKEN`` / ``ANYLO_RUNS_DIR`` /
``ANYLO_PROJECT_DB`` / ``ANYLO_CASES_DIR``）。

实现要点：

* 协议方法：``initialize`` / ``notifications/initialized`` / ``ping`` / ``tools/list`` /
  ``tools/call``（未实现方法返回 JSON-RPC ``-32601``）；
* **严格只暴露 6 个确定性只读 / 计算型工具**：
  ``validate_network`` / ``run_no_scenario`` / ``diagnose_infeasibility`` / ``stress_test_des``
  （3.3）与 ``validate_assumption_set`` / ``evaluate_financial_gap``（4.1-2）；
  **不暴露任何修改或删除工程库主数据的写工具**（见 :func:`assert_read_only_tools`）——
  假设集的落库与确认只经 Headless REST / CLI / SDK，不经 MCP；
* 计算全部复用 3.1/3.2 底座与硬门禁（本地直连协调器，或指向运行中的 Headless Server），
  不绕过零 ``ERROR`` 门禁 / P3.3 运行硬门禁；
* 协议通道保护：进程内 ``stdout`` 改道 ``stderr``，仅 JSON-RPC 响应写入原始 ``stdout``。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from engine.headless.cli import (
    CliError,
    LocalBackend,
    RemoteBackend,
    build_local_config,
)

#: 协议版本（客户端请求的版本在 :data:`SUPPORTED_PROTOCOL_VERSIONS` 内则回显）
PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = frozenset({"2024-11-05", "2025-03-26", "2025-06-18"})
SERVER_NAME = "anylo-headless"
SERVER_VERSION = "4.1.2"

#: 严禁暴露的写操作工具名关键字（自检用）
WRITE_TOOL_KEYWORDS: tuple[str, ...] = (
    "create",
    "update",
    "delete",
    "remove",
    "write",
    "insert",
    "import",
    "commit",
    "confirm",
    "sync",
    "cancel",
    "modify",
    "patch",
    "upsert",
)

NO_LEVELS = ("L0", "L1", "L2", "L3")

_CASE_PATH_SCHEMA: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "description": "案例目录或 .zip 案例包的绝对路径（保留 case.yaml 计划期口径与 scenarios 覆盖）",
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "validate_network",
        "title": "校验网络案例",
        "description": (
            "校验 Anylo 案例 / 案例包（网络与主数据规范），返回结构化 ValidationReport"
            "（单元格级 table / row_id / field / severity / code / message / hint）。"
            "只读：不写入工程库、不执行求解；存在任一 ERROR 时返回阻断报告。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_path": _CASE_PATH_SCHEMA,
                "case_id": {"type": "string", "description": "可选：覆盖案例 ID"},
            },
            "required": ["case_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_no_scenario",
        "title": "执行 NO 情景优化",
        "description": (
            "执行 NO-L0~L3 网络优化（网络设计 / 计划），返回目标分解（cost_breakdown）、"
            "服务水平、全路径 4 视图行数摘要、kpi_publishable 与 run_manifest 摘要。"
            "只计算：不修改工程库主数据。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_path": _CASE_PATH_SCHEMA,
                "level": {
                    "type": "string",
                    "enum": list(NO_LEVELS),
                    "default": "L0",
                    "description": "NO 层级：L0 战略网络 / L1 计划 / L2 排程 / L3 详细",
                },
                "include_paths": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否重建并输出全路径 4 视图（path_detail / gross_margin / product_profitability / destination_profitability）",
                },
                "config": {
                    "type": "object",
                    "description": "NO 配置覆盖（如 period_days / num_periods / time_limit_seconds / solver_preference）",
                    "additionalProperties": True,
                },
            },
            "required": ["case_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "diagnose_infeasibility",
        "title": "诊断不可行冲突",
        "description": (
            "对不可行案例返回结构化中文 IIS（极小冲突子系统）定位与调整建议："
            "冲突约束（含类别 / 期 / 站点 / SKU / 中文描述 / 建议动作）、变量界限与备注；"
            "案例可行时如实返回可行结论与目标值。只计算：不修改工程库主数据。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_path": _CASE_PATH_SCHEMA,
                "level": {"type": "string", "enum": list(NO_LEVELS), "default": "L0"},
                "config": {
                    "type": "object",
                    "description": "NO 配置覆盖（如强制全额履约以复现不可行）",
                    "additionalProperties": True,
                },
            },
            "required": ["case_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "stress_test_des",
        "title": "DES 随机压测",
        "description": (
            "执行 DES 多 Replication 离散事件随机压测，返回 OTIF P10/P50/P90 置信带、"
            "TTR（恢复时间）分布与 run_manifest 摘要。只计算：不修改工程库主数据。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_path": _CASE_PATH_SCHEMA,
                "replications": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "description": "复制次数（默认 DesConfig 的 10）",
                },
                "seed": {"type": "integer", "description": "基础随机种子（默认 42）"},
                "des_config": {
                    "type": "object",
                    "description": "DesConfig 覆盖（如 enable_disruptions / record_traces / parallel_mode / max_workers）",
                    "additionalProperties": True,
                },
            },
            "required": ["case_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "validate_assumption_set",
        "title": "校验商业假设集",
        "description": (
            "按 schema_registry 统一规则校验商业假设集载荷（假设集头 / 假设明细 / AOP 目标），"
            "返回单元格级 ValidationReport 与确定性版本哈希。"
            "只读：不写工程库、不要求确认，输出显式标注 assumption_set_confirmed = false。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "payload": {
                    "type": "object",
                    "minProperties": 1,
                    "description": "假设集载荷：assumption_set / assumptions / aop_targets（记录列表）",
                    "additionalProperties": True,
                }
            },
            "required": ["payload"],
            "additionalProperties": False,
        },
    },
    {
        "name": "evaluate_financial_gap",
        "title": "评估 AOP 缺口与权衡卡",
        "description": (
            "对 1..N 套已解方案评估 AOP 缺口，输出缺口瀑布与权衡卡（经营状态 / gap_publishable / "
            "行动建议）。只计算：不修改工程库主数据，也不改写 NoPlanResult.kpi_publishable。"
            "给出 assumption_set_id 时走有状态门禁（版本哈希 + 确认状态，未确认 / 确认后被改即阻断）；"
            "缺省为无状态沙盘，输出标注 assumption_set_confirmed = false。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "payload": {
                    "type": "object",
                    "minProperties": 1,
                    "description": (
                        "缺口评估入参：plans（方案财务口径列表）+ 可选 baseline_plan_id / "
                        "on_track_tolerance / at_risk_tolerance；无状态模式还需带假设集载荷（含 aop_targets）"
                    ),
                    "additionalProperties": True,
                },
                "project_id": {"type": "string", "description": "有状态模式：工程 ID"},
                "scenario_id": {"type": "string", "description": "有状态模式：情景 ID"},
                "assumption_set_id": {"type": "string", "description": "有状态模式：假设集 ID"},
            },
            "required": ["payload"],
            "additionalProperties": False,
        },
    },
]

TOOL_NAMES: tuple[str, ...] = tuple(str(tool["name"]) for tool in TOOLS)


class JsonRpcError(RuntimeError):
    """JSON-RPC 协议级错误。"""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = int(code)
        self.message = str(message)
        self.data = data


def assert_read_only_tools(tools: Sequence[Mapping[str, Any]] | None = None) -> None:
    """自检：工具清单不得包含任何写库 / 越权工具名。"""
    for tool in tools if tools is not None else TOOLS:
        name = str(tool.get("name") or "").lower()
        hit = [keyword for keyword in WRITE_TOOL_KEYWORDS if keyword in name]
        if hit:
            raise AssertionError(f"检测到疑似写操作工具：{name}（命中 {hit}）")


# ---------------------------------------------------------------------------
# 参数校验
# ---------------------------------------------------------------------------


def _reject_unknown(arguments: Mapping[str, Any], tool_name: str) -> None:
    schema = next(tool["inputSchema"] for tool in TOOLS if tool["name"] == tool_name)
    unknown = sorted(set(arguments) - set(schema["properties"]))
    if unknown:
        raise JsonRpcError(-32602, f"工具 {tool_name} 收到未知参数：{unknown}")


def _require_case_path(arguments: Mapping[str, Any]) -> str:
    value = arguments.get("case_path")
    if not isinstance(value, str) or not value.strip():
        raise JsonRpcError(-32602, "case_path 必须是非空字符串（案例目录或 .zip 案例包路径）")
    return value.strip()


def _optional_level(arguments: Mapping[str, Any]) -> str:
    level = str(arguments.get("level") or "L0").upper()
    if level not in NO_LEVELS:
        raise JsonRpcError(-32602, f"level 必须是 {list(NO_LEVELS)} 之一：{level}")
    return level


def _optional_config(arguments: Mapping[str, Any]) -> dict[str, Any] | None:
    config = arguments.get("config")
    if config is None:
        return None
    if not isinstance(config, Mapping):
        raise JsonRpcError(-32602, "config 必须是对象")
    return dict(config)


def _optional_int(arguments: Mapping[str, Any], key: str) -> int | None:
    value = arguments.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise JsonRpcError(-32602, f"{key} 必须是整数")
    return int(value)


# ---------------------------------------------------------------------------
# 工具实现（全部只读 / 计算型）
# ---------------------------------------------------------------------------


def _tool_validate_network(arguments: Mapping[str, Any], backend: Any) -> dict[str, Any]:
    _reject_unknown(arguments, "validate_network")
    body = backend.validate(
        _require_case_path(arguments), case_id=arguments.get("case_id") or None
    )
    report = body.get("report") or {}
    return {
        "ok": True,
        "counts": report.get("counts"),
        "blocking": report.get("blocking"),
        "issues": report.get("issues") or [],
        "input_dir": body.get("input_dir"),
        "note": body.get("note"),
    }


def _tool_run_no_scenario(arguments: Mapping[str, Any], backend: Any) -> dict[str, Any]:
    _reject_unknown(arguments, "run_no_scenario")
    body = backend.solve_no(
        _require_case_path(arguments),
        level=_optional_level(arguments),
        include_paths=bool(arguments.get("include_paths") or False),
        config=_optional_config(arguments),
    )
    result = body.get("result") or {}
    summary = result.get("summary") or {}
    return {
        "job_id": (body.get("job") or {}).get("job_id"),
        "solve_status": result.get("solve_status"),
        "objective_total": result.get("objective_total"),
        "cost_breakdown": summary.get("cost_breakdown"),
        "service": summary.get("service"),
        "paths": summary.get("paths"),
        "paths_notes": summary.get("paths_notes"),
        "kpi_publishable": result.get("kpi_publishable"),
        "kpi_gate_reason": result.get("kpi_gate_reason"),
        "input_sha256": result.get("input_sha256"),
        "output_sha256": result.get("output_sha256"),
        "run_manifest": body.get("manifest_summary"),
    }


def _tool_diagnose_infeasibility(arguments: Mapping[str, Any], backend: Any) -> dict[str, Any]:
    _reject_unknown(arguments, "diagnose_infeasibility")
    body = backend.solve_no(
        _require_case_path(arguments),
        level=_optional_level(arguments),
        include_paths=False,
        config=_optional_config(arguments),
    )
    result = body.get("result") or {}
    summary = result.get("summary") or {}
    iis = summary.get("iis")
    diagnostics = list(result.get("errors") or summary.get("diagnostics") or [])
    if iis is None:
        return {
            "feasible": True,
            "solve_status": result.get("solve_status"),
            "objective_total": result.get("objective_total"),
            "iis": None,
            "diagnostics_zh": diagnostics,
            "message_zh": "案例可行，未产生 IIS 冲突子系统。",
            "run_manifest": body.get("manifest_summary"),
        }
    return {
        "feasible": False,
        "solve_status": result.get("solve_status"),
        "objective_total": None,
        "iis": {
            "extracted": iis.get("extracted"),
            "error": iis.get("error"),
            "method": iis.get("method"),
            "solver_name": iis.get("solver_name"),
            "constraints": iis.get("constraints") or [],
            "var_bounds": iis.get("var_bounds") or [],
            "notes": iis.get("notes") or [],
        },
        "diagnostics_zh": diagnostics,
        "message_zh": "模型不可行：以下约束与变量界限构成极小冲突子系统（IIS），可按建议动作调整。",
        "run_manifest": body.get("manifest_summary"),
    }


def _tool_stress_test_des(arguments: Mapping[str, Any], backend: Any) -> dict[str, Any]:
    _reject_unknown(arguments, "stress_test_des")
    des_config = arguments.get("des_config")
    if des_config is not None and not isinstance(des_config, Mapping):
        raise JsonRpcError(-32602, "des_config 必须是对象")
    body = backend.stress_test_des(
        _require_case_path(arguments),
        replications=_optional_int(arguments, "replications"),
        seed=_optional_int(arguments, "seed"),
        des_config=dict(des_config) if isinstance(des_config, Mapping) else None,
    )
    result = body.get("result") or {}
    summary = result.get("summary") or {}
    return {
        "job_id": (body.get("job") or {}).get("job_id"),
        "solve_status": result.get("solve_status"),
        "n_replications": summary.get("n_replications"),
        "otif_band": summary.get("otif_band"),
        "ttr_band": summary.get("ttr_band"),
        "run_manifest": body.get("manifest_summary"),
    }


def _require_payload(arguments: Mapping[str, Any]) -> dict[str, Any]:
    value = arguments.get("payload")
    if not isinstance(value, Mapping) or not value:
        raise JsonRpcError(-32602, "payload 必须是非空对象")
    return dict(value)


def _optional_text(arguments: Mapping[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise JsonRpcError(-32602, f"{key} 必须是非空字符串")
    return value.strip()


def _tool_validate_assumption_set(arguments: Mapping[str, Any], backend: Any) -> dict[str, Any]:
    _reject_unknown(arguments, "validate_assumption_set")
    body = backend.assumptions_validate(_require_payload(arguments))
    report = body.get("report") or {}
    return {
        "ok": True,
        "counts": report.get("counts"),
        "blocking": report.get("blocking"),
        "issues": report.get("issues") or [],
        "version_hash": body.get("version_hash"),
        "assumption_set_confirmed": body.get("assumption_set_confirmed"),
        "note": body.get("note"),
    }


def _tool_evaluate_financial_gap(arguments: Mapping[str, Any], backend: Any) -> dict[str, Any]:
    _reject_unknown(arguments, "evaluate_financial_gap")
    body = backend.assumptions_evaluate_gap(
        _require_payload(arguments),
        project_id=_optional_text(arguments, "project_id"),
        scenario_id=_optional_text(arguments, "scenario_id"),
        assumption_set_id=_optional_text(arguments, "assumption_set_id"),
    )
    return {"ok": True, **dict(body)}


TOOL_HANDLERS = {
    "validate_network": _tool_validate_network,
    "run_no_scenario": _tool_run_no_scenario,
    "diagnose_infeasibility": _tool_diagnose_infeasibility,
    "stress_test_des": _tool_stress_test_des,
    "validate_assumption_set": _tool_validate_assumption_set,
    "evaluate_financial_gap": _tool_evaluate_financial_gap,
}


# ---------------------------------------------------------------------------
# JSON-RPC 2.0
# ---------------------------------------------------------------------------


def _result(message_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def _error(message_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": message_id, "error": error}


def _tool_result(payload: Mapping[str, Any], *, is_error: bool) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2, default=str)}],
        "structuredContent": dict(payload),
        "isError": bool(is_error),
    }


def _call_tool(params: Mapping[str, Any], backend: Any) -> dict[str, Any]:
    name = params.get("name")
    if not isinstance(name, str) or name not in TOOL_HANDLERS:
        raise JsonRpcError(-32602, f"未知工具：{name}（可用 {list(TOOL_NAMES)}）")
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, Mapping):
        raise JsonRpcError(-32602, "arguments 必须是对象")
    try:
        payload = TOOL_HANDLERS[name](arguments, backend)
    except CliError as exc:
        payload = {
            "ok": False,
            "tool": name,
            "error": exc.detail.get("error") or "BLOCKED",
            "message": str(exc),
            "detail": exc.detail,
            "report": exc.report,
        }
        return _tool_result(payload, is_error=True)
    return _tool_result(payload, is_error=False)


def handle_message(message: Mapping[str, Any], backend_factory: Any) -> dict[str, Any] | None:
    """处理单条 JSON-RPC 消息；通知（无 ``id``）不返回响应。"""
    if message.get("jsonrpc") != "2.0":
        return _error(message.get("id"), -32600, "仅支持 JSON-RPC 2.0")
    method = message.get("method")
    message_id = message.get("id")
    params = message.get("params") or {}
    if not isinstance(params, Mapping):
        return _error(message_id, -32602, "params 必须是对象")

    if message_id is None:  # 通知：notifications/initialized 等一律不响应
        return None

    try:
        if method == "initialize":
            requested = str(params.get("protocolVersion") or PROTOCOL_VERSION)
            return _result(
                message_id,
                {
                    "protocolVersion": requested
                    if requested in SUPPORTED_PROTOCOL_VERSIONS
                    else PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "instructions": (
                        "Anylo Headless MCP：只提供 6 个只读 / 计算型工具"
                        "（validate_network / run_no_scenario / diagnose_infeasibility / stress_test_des"
                        " / validate_assumption_set / evaluate_financial_gap），"
                        "不提供任何修改工程库主数据的工具。"
                    ),
                },
            )
        if method == "ping":
            return _result(message_id, {})
        if method == "tools/list":
            assert_read_only_tools()
            return _result(message_id, {"tools": TOOLS})
        if method == "tools/call":
            try:
                backend = backend_factory()
            except CliError as exc:
                return _result(
                    message_id,
                    _tool_result(
                        {
                            "ok": False,
                            "error": exc.detail.get("error") or "BACKEND_UNAVAILABLE",
                            "message": str(exc),
                            "detail": exc.detail,
                        },
                        is_error=True,
                    ),
                )
            return _result(message_id, _call_tool(params, backend))
        return _error(message_id, -32601, f"未实现的方法：{method}")
    except JsonRpcError as exc:
        return _error(message_id, exc.code, exc.message, exc.data)


def serve(backend_factory: Any, *, stdin: Any = None, stdout: Any = None) -> int:
    """newline-delimited JSON-RPC 2.0 主循环（stdin → stdout）。"""
    source = stdin if stdin is not None else sys.stdin
    sink = stdout if stdout is not None else sys.stdout
    for line in source:
        text = line.strip()
        if not text:
            continue
        try:
            message = json.loads(text)
        except json.JSONDecodeError as exc:
            sink.write(json.dumps(_error(None, -32700, f"JSON 解析失败：{exc}"), ensure_ascii=False) + "\n")
            sink.flush()
            continue
        messages = message if isinstance(message, list) else [message]
        for item in messages:
            if not isinstance(item, Mapping):
                sink.write(json.dumps(_error(None, -32600, "消息必须是对象"), ensure_ascii=False) + "\n")
                sink.flush()
                continue
            response = handle_message(item, backend_factory)
            if response is not None:
                sink.write(json.dumps(response, ensure_ascii=False, default=str) + "\n")
                sink.flush()
    return 0


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m engine.headless.mcp_server",
        description="Anylo Headless MCP Server（JSON-RPC 2.0 over stdio，只读 / 计算型工具）",
    )
    parser.add_argument("--mode", choices=["local", "remote"], help="本地直连（默认）或远程 Headless Server")
    parser.add_argument("--server", help="远程 Headless Server 地址（默认读 ANYLO_SERVER_URL）")
    parser.add_argument("--token", help="Bearer 令牌（默认读 ANYLO_API_TOKEN）")
    parser.add_argument("--runs-dir", help="本地模式作业目录（默认读 ANYLO_RUNS_DIR）")
    parser.add_argument("--project-db", help="本地模式工程库（默认读 ANYLO_PROJECT_DB）")
    parser.add_argument("--cases-dir", help="本地模式案例库（默认读 ANYLO_CASES_DIR）")
    return parser


def make_backend_factory(args: argparse.Namespace) -> Any:
    """惰性构建后端（``initialize`` / ``tools/list`` 不需要后端）。"""
    state: dict[str, Any] = {}

    def factory() -> Any:
        if "backend" not in state:
            mode = str(args.mode or os.environ.get("ANYLO_MCP_MODE") or "local").lower()
            server = args.server or os.environ.get("ANYLO_SERVER_URL")
            if mode == "remote":
                if not server:
                    raise JsonRpcError(-32602, "远程模式需提供 --server 或 ANYLO_SERVER_URL")
                state["backend"] = RemoteBackend(
                    server, token=args.token or os.environ.get("ANYLO_API_TOKEN")
                )
            else:
                state["backend"] = LocalBackend(build_local_config(args))
        return state["backend"]

    return factory


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    protocol_out = sys.stdout
    protocol_in = sys.stdin
    for stream in (protocol_out, protocol_in):
        try:  # 统一 UTF-8，避免 Windows 默认代码页破坏中文 JSON-RPC
            stream.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 - 非 TextIOWrapper 时保持默认
            pass
    # 协议通道保护：进程内一切 print / 日志改走 stderr
    sys.stdout = sys.stderr
    try:
        return serve(make_backend_factory(args), stdin=protocol_in, stdout=protocol_out)
    finally:
        sys.stdout = protocol_out


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
