"""Phase 3 / 3.3：标准 MCP Server 真实 stdio JSON-RPC 2.0 端到端验收。

每个用例都通过**真实子进程**（``python -m engine.headless.mcp_server``）的
**stdin / stdout JSON-RPC 2.0 管道**交互，覆盖：

1. ``initialize`` → ``notifications/initialized`` → ``tools/list``：严格只有 6 个只读 / 计算型工具
   （3.3 的 4 个 + 4.1-2 的 ``validate_assumption_set`` / ``evaluate_financial_gap``），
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
    # 4.1-2 新增：假设集校验与 AOP 缺口评估（均为只读 / 计算型，不暴露任何写库工具）
    "validate_assumption_set",
    "evaluate_financial_gap",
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
    """``tools/list`` 严格只有 6 个只读 / 计算型工具，且自检无写库越权工具。"""
    assert mcp.request("ping")["result"] == {}

    tools = mcp.request("tools/list")["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert names == EXPECTED_TOOLS
    assert names == set(TOOL_NAMES)

    for tool in tools:
        assert tool["description"].strip()
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        if tool["name"] in {"validate_assumption_set", "evaluate_financial_gap"}:
            # 4.1-2 新工具的必填入参是 payload（假设集 / 缺口评估载荷），不是 case_path
            assert schema["required"] == ["payload"]
            assert "payload" in schema["properties"]
        else:
            assert schema["required"] == ["case_path"]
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


# ---------------------------------------------------------------- 6 4.1-2 假设集与缺口评估

ASSUMPTION_PAYLOAD: dict[str, Any] = {
    "assumption_set": {
        "project_id": "P-MCP",
        "scenario_id": "BASE",
        "assumption_set_id": "AS-MCP",
        "name": "MCP 沙盘假设集",
    },
    "assumptions": [
        {
            "assumption_set_id": "AS-MCP",
            "assumption_type": "RAW_MATERIAL_PRICE",
            "scope": "GLOBAL",
            "target_id": "*",
            "multiplier": 1.15,
        }
    ],
    "aop_targets": [
        {"assumption_set_id": "AS-MCP", "metric": "revenue_cny", "target_value": 1000.0},
        {"assumption_set_id": "AS-MCP", "metric": "gross_profit_cny", "target_value": 200.0},
        {"assumption_set_id": "AS-MCP", "metric": "otif_ratio", "target_value": 0.9},
    ],
}

GAP_PLANS: list[dict[str, Any]] = [
    {
        "plan_id": "P1",
        "label": "基准方案",
        "revenue_cny": 1000.0,
        "gross_profit_cny": 180.0,
        "working_capital_cny": 300.0,
        "working_capital_cost_cny": 12.0,
        "otif_p10": 0.82,
        "otif_p50": 0.9,
        "otif_p90": 0.95,
        "kpi_publishable": True,
    },
    {
        "plan_id": "P2",
        "label": "方案二",
        "revenue_cny": 1000.0,
        "gross_profit_cny": 150.0,
        "working_capital_cny": 240.0,
        "otif_p10": 0.88,
        "kpi_publishable": True,
    },
]


def test_mcp_validate_assumption_set(mcp: _McpClient) -> None:
    """``validate_assumption_set``：无状态沙盘校验 + 版本哈希，输出 ``assumption_set_confirmed=false``。"""
    ok = mcp.call_tool("validate_assumption_set", {"payload": ASSUMPTION_PAYLOAD})
    assert ok["isError"] is False
    payload = ok["structuredContent"]
    assert payload["counts"]["ERROR"] == 0
    assert payload["blocking"] is False
    assert payload["assumption_set_confirmed"] is False
    assert payload["version_hash"]

    blocked = mcp.call_tool(
        "validate_assumption_set",
        {
            "payload": {
                **ASSUMPTION_PAYLOAD,
                "aop_targets": [
                    {"assumption_set_id": "AS-MCP", "metric": "otif_ratio", "target_value": 1.5}
                ],
            }
        },
    )
    assert blocked["isError"] is True
    issues = blocked["structuredContent"]["report"]["issues"]
    assert any(issue["code"] == "E_CONDITIONAL" for issue in issues)

    unknown_argument = mcp.request(
        "tools/call",
        {"name": "validate_assumption_set", "arguments": {"payload": ASSUMPTION_PAYLOAD, "force": True}},
    )
    assert unknown_argument["error"]["code"] == -32602


def test_mcp_evaluate_financial_gap_stateless(mcp: _McpClient) -> None:
    """``evaluate_financial_gap``（无状态）：缺口瀑布 + 权衡卡，经营缺口不改写 ``kpi_publishable``。"""
    result = mcp.call_tool(
        "evaluate_financial_gap",
        {"payload": {**ASSUMPTION_PAYLOAD, "plans": GAP_PLANS, "baseline_plan_id": "P1"}},
    )
    assert result["isError"] is False
    body = result["structuredContent"]
    assert body["assumption_set_confirmed"] is False
    assert body["baseline_plan_id"] == "P1"
    cards = {card["plan_id"]: card for card in body["cards"]}
    assert set(cards) == {"P1", "P2"}
    assert cards["P1"]["business_status"] in {"ON_TRACK", "AT_RISK", "GAP_EXCEEDED"}
    assert cards["P1"]["gap_publishable"] is True
    # 经营缺口不得改写既有 kpi_publishable
    assert cards["P1"]["kpi_publishable"] is True
    assert cards["P2"]["kpi_publishable"] is True
    # 毛利未达 AOP 目标 → 缺口为正；方案二相对基准利润更差
    assert cards["P1"]["gross_profit_shortfall_cny"] == 20.0
    assert cards["P2"]["profit_delta_vs_baseline_cny"] == -30.0

    caliber = mcp.call_tool(
        "evaluate_financial_gap",
        {
            "payload": {
                **ASSUMPTION_PAYLOAD,
                "plans": [
                    {
                        **GAP_PLANS[0],
                        "revenue_cny": 0.0,
                        "caliber_gaps": {"revenue_cny": "产品未配售价，收入归零"},
                    }
                ],
            }
        },
    )
    assert caliber["isError"] is False
    card = caliber["structuredContent"]["cards"][0]
    assert card["gap_publishable"] is False
    assert "收入" in card["gap_gate_reason"]
    assert card["kpi_publishable"] is True
