"""Phase 3 / 3.3：标准 MCP Server 真实 stdio JSON-RPC 2.0 端到端验收。

每个用例都通过**真实子进程**（``python -m engine.headless.mcp_server``）的
**stdin / stdout JSON-RPC 2.0 管道**交互，覆盖：

1. ``initialize`` → ``notifications/initialized`` → ``tools/list``：严格只有 4 个只读 / 计算型工具，
   且**无任何写库越权工具**；
2. ``validate_network``：合法输入通过、含 ``ERROR`` 输入被零 ERROR 硬门禁阻断（带单元格级报告）；
3. ``run_no_scenario``：目标分解 + 全路径 4 视图摘要 + ``kpi_publishable`` + ``run_manifest``；
4. ``diagnose_infeasibility``：不可行案例返回结构化中文 IIS 冲突定位与建议；
5. ``stress_test_des``：OTIF P10/P50/P90 置信带与 TTR 分布；
6. 协议级错误：未实现方法 ``-32601``、未知工具 / 未知参数 ``-32602``、``ping``。

夹具见 :mod:`headless_support`（真实案例临时副本；``cases/`` 与 ``output/project.sqlite`` 不被改动）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from headless_support import (  # noqa: E402 - 需先注入 tests 目录
    CASE_NAME,
    INFEASIBLE_CONFIG,
    ROOT,
    SOLVE_CONFIG,
    make_case_copy,
    make_error_case,
    make_infeasible_case,
)

from engine.headless.mcp_server import (  # noqa: E402
    TOOL_NAMES,
    WRITE_TOOL_KEYWORDS,
    assert_read_only_tools,
)

DES_CONFIG = {"enable_disruptions": False, "record_traces": False}
EXPECTED_TOOLS = {
    "validate_network",
    "run_no_scenario",
    "diagnose_infeasibility",
    "stress_test_des",
}


class _McpClient:
    """真实子进程 + newline-delimited JSON-RPC 2.0 客户端。"""

    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self._proc = proc
        self._next_id = 0

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self._proc.poll() is None, "MCP Server 子进程已退出"
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        if params is not None:
            payload["params"] = params
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        assert line.strip(), f"MCP Server 未响应（{method}），stderr={self._proc.stderr.read()[-500:]}"
        response = json.loads(line)
        assert response["jsonrpc"] == "2.0"
        assert response["id"] == self._next_id
        return response

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = self.request("tools/call", {"name": name, "arguments": arguments})
        assert "error" not in response, response
        return response["result"]

    def close(self) -> None:
        try:
            self._proc.stdin.close()
        except OSError:  # pragma: no cover - 已关闭
            pass
        self._proc.wait(timeout=60)


@pytest.fixture(scope="module")
def case_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_case_copy(tmp_path_factory.mktemp("mcp_case") / CASE_NAME)


@pytest.fixture(scope="module")
def error_case_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_error_case(tmp_path_factory.mktemp("mcp_bad_case") / CASE_NAME)


@pytest.fixture(scope="module")
def infeasible_case_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_infeasible_case(tmp_path_factory.mktemp("mcp_infeasible_case") / CASE_NAME)


@pytest.fixture(scope="module")
def mcp(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """真实 ``python -m engine.headless.mcp_server`` 子进程（本地直连模式）。"""
    runs_dir = tmp_path_factory.mktemp("mcp_runs")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["ANYLO_RUNS_DIR"] = str(runs_dir)
    env["ANYLO_PROJECT_DB"] = str(runs_dir / "project.sqlite")
    env["ANYLO_CASES_DIR"] = str(runs_dir / "cases")
    env["ANYLO_MCP_MODE"] = "local"
    for key in ("ANYLO_SERVER_URL", "ANYLO_API_TOKEN", "ANYLO_API_TOKENS"):
        env.pop(key, None)

    proc = subprocess.Popen(  # noqa: S603 - 固定解释器 + 仓库内模块
        [sys.executable, "-m", "engine.headless.mcp_server"],
        cwd=str(ROOT),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    client = _McpClient(proc)
    try:
        init = client.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "anylo-3.3-acceptance", "version": "1.0"},
            },
        )
        assert init["result"]["serverInfo"]["name"] == "anylo-headless"
        assert init["result"]["capabilities"]["tools"] == {"listChanged": False}
        client.notify("notifications/initialized")
        yield client
    finally:
        client.close()


# ---------------------------------------------------------------- 1 协议与工具清单


def test_mcp_initialize_ping_and_read_only_tool_list(mcp: _McpClient) -> None:
    """``tools/list`` 严格只有 4 个只读 / 计算型工具，且自检无写库越权工具。"""
    assert mcp.request("ping")["result"] == {}

    tools = mcp.request("tools/list")["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert names == EXPECTED_TOOLS
    assert names == set(TOOL_NAMES)

    for tool in tools:
        assert tool["description"].strip()
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert schema["required"] == ["case_path"]
        assert schema["additionalProperties"] is False
        assert "case_path" in schema["properties"]

    # 显式越权自检：工具名不得命中任何写操作关键字
    assert_read_only_tools(tools)
    for name in names:
        assert not any(keyword in name.lower() for keyword in WRITE_TOOL_KEYWORDS)


def test_mcp_protocol_errors(mcp: _McpClient) -> None:
    """未实现方法 ``-32601``；未知工具 / 未知参数 / 缺必填参数 ``-32602``。"""
    unknown_method = mcp.request("tools/write_project")
    assert unknown_method["error"]["code"] == -32601

    unknown_tool = mcp.request("tools/call", {"name": "delete_project", "arguments": {}})
    assert unknown_tool["error"]["code"] == -32602

    unknown_argument = mcp.request(
        "tools/call",
        {"name": "validate_network", "arguments": {"case_path": "x", "force": True}},
    )
    assert unknown_argument["error"]["code"] == -32602

    missing_required = mcp.request("tools/call", {"name": "validate_network", "arguments": {}})
    assert missing_required["error"]["code"] == -32602


# ---------------------------------------------------------------- 2 校验与硬门禁


def test_mcp_validate_network_ok_and_error_blocked(
    mcp: _McpClient, case_dir: Path, error_case_dir: Path
) -> None:
    """合法输入通过；含 ``ERROR`` 输入被阻断并返回单元格级报告（``isError=true``）。"""
    ok = mcp.call_tool("validate_network", {"case_path": str(case_dir)})
    assert ok["isError"] is False
    assert ok["structuredContent"]["counts"]["ERROR"] == 0
    assert ok["content"][0]["type"] == "text"

    blocked = mcp.call_tool("validate_network", {"case_path": str(error_case_dir)})
    assert blocked["isError"] is True
    report = blocked["structuredContent"]["report"]
    issue = report["issues"][0]
    assert issue["table"] == "demand_orders"
    assert issue["field"] == "order_qty"
    assert issue["severity"] == "ERROR"
    assert issue["code"] == "E_RANGE"


# ---------------------------------------------------------------- 3 NO 求解


def test_mcp_run_no_scenario(mcp: _McpClient, case_dir: Path) -> None:
    """``run_no_scenario``：目标分解、全路径 4 视图摘要、``kpi_publishable`` 与 ``run_manifest``。"""
    result = mcp.call_tool(
        "run_no_scenario",
        {
            "case_path": str(case_dir),
            "level": "L0",
            "include_paths": True,
            "config": SOLVE_CONFIG,
        },
    )
    assert result["isError"] is False
    payload = result["structuredContent"]
    assert payload["solve_status"] == "OPTIMAL"
    assert payload["objective_total"] is not None
    assert payload["cost_breakdown"]
    assert payload["service"]["service_level"] is not None
    assert set(payload["paths"]) == {
        "path_detail",
        "gross_margin",
        "product_profitability",
        "destination_profitability",
    }
    assert payload["kpi_publishable"] is True
    assert payload["run_manifest"]["job_type"] == "NO_SOLVE"
    assert payload["output_sha256"]


# ---------------------------------------------------------------- 4 不可行诊断


def test_mcp_diagnose_infeasibility_returns_chinese_iis(
    mcp: _McpClient, infeasible_case_dir: Path
) -> None:
    """不可行案例：``feasible=false`` + 结构化中文 IIS 冲突定位与建议。"""
    result = mcp.call_tool(
        "diagnose_infeasibility",
        {
            "case_path": str(infeasible_case_dir),
            "level": "L1",
            "config": INFEASIBLE_CONFIG,
        },
    )
    assert result["isError"] is False
    payload = result["structuredContent"]
    assert payload["feasible"] is False
    assert payload["solve_status"] == "INFEASIBLE"
    iis = payload["iis"]
    assert iis is not None
    assert {"extracted", "error", "method", "constraints", "var_bounds"} <= set(iis)
    if iis["extracted"]:
        assert iis["constraints"] or iis["var_bounds"]
        assert any(
            item.get("description_zh")
            for item in list(iis["constraints"]) + list(iis["var_bounds"])
        ), "结构化 IIS 至少要给出一条中文说明"
    assert payload["diagnostics_zh"], "必须给出中文诊断"
    assert any("不可行" in line for line in payload["diagnostics_zh"])
    assert "IIS" in payload["message_zh"]


def test_mcp_diagnose_feasible_case_reports_feasible(mcp: _McpClient, case_dir: Path) -> None:
    """可行案例如实返回可行结论，不伪造 IIS。"""
    result = mcp.call_tool(
        "diagnose_infeasibility", {"case_path": str(case_dir), "level": "L0", "config": SOLVE_CONFIG}
    )
    assert result["isError"] is False
    payload = result["structuredContent"]
    assert payload["feasible"] is True
    assert payload["iis"] is None
    assert payload["objective_total"] is not None


# ---------------------------------------------------------------- 5 DES 压测


def test_mcp_stress_test_des(mcp: _McpClient, case_dir: Path) -> None:
    """``stress_test_des``：OTIF P10/P50/P90 置信带、TTR 分布与 ``run_manifest``。"""
    result = mcp.call_tool(
        "stress_test_des",
        {
            "case_path": str(case_dir),
            "replications": 2,
            "seed": 42,
            "des_config": DES_CONFIG,
        },
    )
    assert result["isError"] is False
    payload = result["structuredContent"]
    assert payload["solve_status"] == "COMPLETED"
    assert set(payload["otif_band"]) == {"mean", "p10", "p50", "p90"}
    assert {"mean_days", "p50_days", "p90_days", "max_days", "trigger_rate"} <= set(
        payload["ttr_band"]
    )
    assert payload["n_replications"] == 2
    assert payload["run_manifest"]["job_type"] == "DES_STRESS"
