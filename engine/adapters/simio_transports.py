"""Simio L2 双通道传输层（Channel 1: MCP 直连闭环 + Channel 2: CSV/JSON 文件包与 Web API）。"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx
import pandas as pd

from engine.adapters.simio_isa95_mapper import (
    ISA95_INPUT_TABLES,
    ISA95_LOG_TYPES,
    SIMIO_CONTRACT_VERSION,
    SimioIsa95Package,
)


class SimioTransportError(RuntimeError):
    """Simio 传输层通用通信或运行错误。"""


class SimioSafetyGateError(SimioTransportError):
    """MCP Pre-flight 安全门禁拦截异常（如当前打开模型未声明目标契约版本或名称不匹配）。"""


class SimioAwaitingExternalRunError(SimioTransportError):
    """离线文件包或 Web API 批次已就绪，等待外部 Simio 实例完成导入、运行与回传。"""

    def __init__(self, message: str, in_dir: Path, out_dir: Path, run_id: str) -> None:
        super().__init__(message)
        self.in_dir = in_dir
        self.out_dir = out_dir
        self.run_id = run_id


@dataclass
class SimioRawResult:
    """从 Simio 传输通道回收的原始输出表、原生日志与实验统计集合。"""

    outputs: dict[str, pd.DataFrame] = field(default_factory=dict)
    logs: dict[str, pd.DataFrame] = field(default_factory=dict)
    experiment_stats: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class SimioTransport(Protocol):
    """Simio 传输通道抽象协议。"""

    transport_name: str

    def execute(self, package: SimioIsa95Package) -> SimioRawResult:
        """投递标准化 ISA-95 输入包并回收原始执行结果与日志。"""
        ...


def _df_to_json_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []
    records = json.loads(df.to_json(orient="records", date_format="iso"))
    return list(records)


def _matrix_to_entries(matrix_df: pd.DataFrame) -> list[dict[str, Any]]:
    if matrix_df is None or matrix_df.empty:
        return []
    entries: list[dict[str, Any]] = []
    for from_key in matrix_df.index:
        for to_key in matrix_df.columns:
            val = matrix_df.loc[from_key, to_key]
            if pd.notna(val):
                entries.append({"from": str(from_key), "to": str(to_key), "value": float(val)})
    return entries


def _safe_table_filename(name: str) -> str:
    cleaned = "".join(ch for ch in name if ch.isalnum() or ch in ("_", "-"))
    if not cleaned:
        raise SimioTransportError(f"非法表名: {name}")
    return cleaned


class SimioMcpTransport:
    """通道 1：Simio Desktop Interactive MCP 直连全自动闭环传输（含安全门禁与零覆盖边界）。"""

    transport_name = "SIMIO_MCP"

    def __init__(
        self,
        endpoint_url: str = "http://localhost:51310/",
        expected_contract_version: str = SIMIO_CONTRACT_VERSION,
        expected_model_name: str | None = None,
        model_path: str | None = None,
        experiment_name: str = "Experiment1",
        poll_interval_seconds: float = 0.5,
        max_wait_seconds: float = 600.0,
        log_page_size: int = 500,
        table_page_size: int = 100,
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.endpoint_url = endpoint_url
        self.expected_contract_version = expected_contract_version
        self.expected_model_name = expected_model_name
        self.model_path = model_path
        self.experiment_name = experiment_name
        self.poll_interval_seconds = max(0.0, float(poll_interval_seconds))
        self.max_wait_seconds = max(1.0, float(max_wait_seconds))
        self.log_page_size = max(1, int(log_page_size))
        self.table_page_size = max(1, min(100, int(table_page_size)))
        self.timeout_seconds = float(timeout_seconds)
        self._injected_client = http_client
        self._rpc_id = 0
        self._session_id: str | None = None

    def _parse_rpc_response(self, resp: httpx.Response) -> dict[str, Any]:
        if resp.status_code >= 400:
            raise SimioTransportError(f"Simio MCP HTTP {resp.status_code}: {resp.text[:300]}")
        ct = resp.headers.get("content-type", "").lower()
        if "text/event-stream" in ct:
            last_obj: dict[str, Any] | None = None
            for line in resp.text.splitlines():
                stripped = line.strip()
                if stripped.startswith("data:"):
                    raw_json = stripped[5:].strip()
                    if raw_json:
                        last_obj = json.loads(raw_json)
            if last_obj is None:
                raise SimioTransportError("Simio MCP SSE 响应中未包含有效 JSON data 事件")
            return last_obj
        return dict(resp.json())

    def _rpc(
        self,
        client: httpx.Client,
        method: str,
        params: dict[str, Any] | None = None,
        is_notification: bool = False,
    ) -> dict[str, Any] | None:
        headers: dict[str, str] = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id

        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not is_notification:
            self._rpc_id += 1
            payload["id"] = self._rpc_id

        resp = client.post(self.endpoint_url, headers=headers, json=payload)
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self._session_id = sid
        if is_notification:
            return None

        parsed = self._parse_rpc_response(resp)
        if "error" in parsed and parsed["error"] is not None:
            raise SimioTransportError(f"Simio MCP JSON-RPC 错误 ({method}): {parsed['error']}")
        return parsed

    def _call_tool(self, client: httpx.Client, tool_name: str, arguments: dict[str, Any]) -> Any:
        res = self._rpc(client, "tools/call", {"name": tool_name, "arguments": arguments})
        assert res is not None
        result = res.get("result", {})
        if isinstance(result, dict) and result.get("isError"):
            raise SimioTransportError(f"Simio MCP 工具 {tool_name} 执行失败: {result}")

        content = result.get("content") if isinstance(result, dict) else None
        if isinstance(content, list) and content:
            first = content[0]
            if isinstance(first, dict) and "text" in first:
                txt = str(first["text"]).strip()
                try:
                    return json.loads(txt)
                except json.JSONDecodeError:
                    return {"text": txt}
        return result

    def _extract_contract_version(self, prop_payload: Any) -> str | None:
        if isinstance(prop_payload, dict):
            if "AnyloContractVersion" in prop_payload:
                val = prop_payload["AnyloContractVersion"]
                return str(val).strip() if val is not None else None
            for list_key in ("properties", "items", "data"):
                items = prop_payload.get(list_key)
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict) and item.get("name") == "AnyloContractVersion":
                            val = item.get("value")
                            return str(val).strip() if val is not None else None
        elif isinstance(prop_payload, list):
            for item in prop_payload:
                if isinstance(item, dict) and item.get("name") == "AnyloContractVersion":
                    val = item.get("value")
                    return str(val).strip() if val is not None else None
        return None

    def _extract_rows(self, payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [r for r in payload if isinstance(r, dict)]
        if isinstance(payload, dict):
            for key in ("rows", "items", "entries", "records", "data"):
                val = payload.get(key)
                if isinstance(val, list):
                    if val and isinstance(val[0], dict):
                        return val
                    # 兼容 columns + rows(二维数组) 返回格式
                    cols = payload.get("columns")
                    if isinstance(cols, list) and val and isinstance(val[0], list):
                        return [dict(zip(cols, r)) for r in val]
                    return []
        return []

    def _is_done_status(self, status_payload: Any, expect_experiment: bool = False) -> bool:
        if not isinstance(status_payload, dict):
            return True
        last_err = status_payload.get("lastError")
        if last_err:
            raise SimioTransportError(f"Simio 执行报错: {last_err}")
        if expect_experiment:
            if status_payload.get("running") is False or status_payload.get("isRunning") is False or status_payload.get("completed") is True:
                return True
            st = str(status_payload.get("status", status_payload.get("state", ""))).lower()
            return st in ("completed", "complete", "finished", "idle", "stopped", "done")
        disp = str(status_payload.get("dispatcherStatus", "")).lower()
        if "running" in status_payload:
            if status_payload["running"] is False and disp in ("", "idle", "completed", "stopped", "done"):
                return True
            return False
        if status_payload.get("isInRunMode") is False and status_payload.get("isRunning") is False:
            return True
        if "isRunning" in status_payload and status_payload["isRunning"] is False:
            return True
        st = str(status_payload.get("status", status_payload.get("state", ""))).lower()
        if st in ("completed", "complete", "finished", "idle", "stopped", "done"):
            return True
        if "isInRunMode" in status_payload and status_payload["isInRunMode"] is False and not st:
            return True
        return False

    def _preflight_gate(self, client: httpx.Client) -> str:
        active_info = self._call_tool(client, "get_active_model", {})
        if not isinstance(active_info, dict) or not active_info.get("active", True):
            raise SimioSafetyGateError("Simio 当前未打开活动模型，拒绝执行 MCP 写入")

        model_obj = active_info.get("model") if isinstance(active_info.get("model"), dict) else active_info
        active_name = str(model_obj.get("name", "")).strip()
        active_path = self.model_path or str(model_obj.get("path", "")).strip() or f"/Project/{active_name or 'Model'}"
        if self.expected_model_name:
            exp = self.expected_model_name.strip()
            desc = str(model_obj.get("description", ""))
            if exp != active_name and exp not in active_path and exp not in desc:
                raise SimioSafetyGateError(
                    f"活动模型 '{active_name}' ({active_path}) 与期望目标 '{exp}' 不匹配，拒绝写入"
                )

        props = self._call_tool(
            client,
            "get_properties",
            {"path": active_path, "propertyNames": "AnyloContractVersion"},
        )
        ver = self._extract_contract_version(props)
        if self.expected_contract_version and ver != self.expected_contract_version:
            raise SimioSafetyGateError(
                f"安全门禁拦截：模型 {active_path} 的 AnyloContractVersion={ver!r}，"
                f"与要求版本 {self.expected_contract_version!r} 不匹配（已阻止任何写入或运行）"
            )

        diag = self._call_tool(client, "get_diagnostics", {"modelPath": active_path})
        if isinstance(diag, dict) and int(diag.get("errorCount", 0)) > 0:
            raise SimioTransportError(f"Simio 模型存在编译诊断错误: {diag.get('errors', [])[:5]}")
        return active_path

    def execute(self, package: SimioIsa95Package) -> SimioRawResult:
        """通过 Interactive MCP 完成安全校验、写表、执行与日志拉取（绝不保存 .spfx）。"""
        self._rpc_id = 0
        self._session_id = None

        def _run_with_client(client: httpx.Client) -> SimioRawResult:
            self._rpc(
                client,
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "anylo-l2-simio", "version": SIMIO_CONTRACT_VERSION},
                },
            )
            self._rpc(client, "notifications/initialized", is_notification=True)

            # 1. Pre-flight 安全门禁
            model_path = self._preflight_gate(client)

            # 2. 若当前处于运行态则停止回退，随后完成时钟与随机性对齐
            cur_status = self._call_tool(client, "get_run_status", {"modelPath": model_path})
            if isinstance(cur_status, dict) and (cur_status.get("isInRunMode") or cur_status.get("running") or cur_status.get("isRunning")):
                self._call_tool(client, "stop_model", {"modelPath": model_path})
            setup_patch = {
                "StartTime": package.horizon_start.split("+")[0],
                "EndTime": package.horizon_end.split("+")[0],
                "RunEndType": "EndingTime",
                "DisableRandomness": bool(package.mode == "plan"),
            }
            self._call_tool(
                client,
                "set_run_setup",
                {"modelPath": model_path, "settingsJson": json.dumps(setup_patch, ensure_ascii=False)},
            )

            # 3. 同步 MaterialColor 字符串列表并写入标准输入表与换型矩阵（仅内存态）
            sku_items = [str(x) for x in package.changeover_matrix.index.tolist()]
            if sku_items:
                self._call_tool(
                    client,
                    "set_list_data",
                    {
                        "path": f"{model_path}/Lists/MaterialColor",
                        "items": json.dumps(sku_items, ensure_ascii=False),
                    },
                )

            for tbl_name in ISA95_INPUT_TABLES:
                df = package.tables.get(tbl_name)
                if df is None:
                    continue
                rows_json = json.dumps(_df_to_json_records(df), ensure_ascii=False)
                self._call_tool(
                    client,
                    "set_table_data",
                    {
                        "path": f"{model_path}/Tables/{tbl_name}",
                        "rows": rows_json,
                        "startRow": 0,
                        "clearExisting": True,
                    },
                )

            mat_entries = _matrix_to_entries(package.changeover_matrix)
            if mat_entries:
                self._call_tool(
                    client,
                    "set_matrix_data",
                    {
                        "path": f"{model_path}/ChangeoverMatrices/MaterialColorMatrix",
                        "entries": json.dumps(mat_entries, ensure_ascii=False),
                    },
                )

            # 4. 按 mode 触发运行并轮询至结束
            exp_path = f"{model_path}/Experiments/{self.experiment_name}"
            if package.mode == "plan":
                self._call_tool(client, "run_model_plan", {"modelPath": model_path})
                status_tool, status_args, is_exp = "get_run_status", {"modelPath": model_path}, False
            elif package.mode == "sim":
                self._call_tool(client, "fast_forward_model", {"modelPath": model_path})
                status_tool, status_args, is_exp = "get_run_status", {"modelPath": model_path}, False
            else:
                self._call_tool(client, "run_experiment", {"path": exp_path})
                status_tool, status_args, is_exp = "get_experiment_run_status", {"path": exp_path}, True

            deadline = time.monotonic() + self.max_wait_seconds
            while True:
                st = self._call_tool(client, status_tool, status_args)
                if self._is_done_status(st, expect_experiment=is_exp):
                    break
                if time.monotonic() > deadline:
                    raise SimioTransportError(f"Simio {package.mode} 执行超时（>{self.max_wait_seconds}s）")
                if self.poll_interval_seconds > 0:
                    time.sleep(self.poll_interval_seconds)

            # 5. 分页拉取输出表与原生 Logs
            use_plan = bool(package.mode == "plan")
            out_tables_to_fetch = ["ManufacturingOrdersOutput", "ManufacturingOrders"]
            if package.routing_mode == "order":
                out_tables_to_fetch.append("Routings")

            outputs: dict[str, pd.DataFrame] = {}
            for tbl_name in out_tables_to_fetch:
                all_rows: list[dict[str, Any]] = []
                offset = 0
                while True:
                    res = self._call_tool(
                        client,
                        "get_table_data",
                        {
                            "path": f"{model_path}/Tables/{tbl_name}",
                            "offset": offset,
                            "limit": self.table_page_size,
                            "getPlanningData": use_plan,
                        },
                    )
                    batch = self._extract_rows(res)
                    all_rows.extend(batch)
                    if (isinstance(res, dict) and res.get("hasMore") is False) or len(batch) < self.table_page_size:
                        break
                    offset += self.table_page_size
                outputs[tbl_name] = pd.DataFrame(all_rows)

            logs: dict[str, pd.DataFrame] = {}
            for log_type in ISA95_LOG_TYPES:
                log_rows: list[dict[str, Any]] = []
                offset = 0
                while True:
                    res = self._call_tool(
                        client,
                        "query_log",
                        {
                            "modelPath": model_path,
                            "logType": log_type,
                            "offset": offset,
                            "limit": self.log_page_size,
                            "usePlanningLogs": use_plan,
                        },
                    )
                    batch = self._extract_rows(res)
                    log_rows.extend(batch)
                    if (isinstance(res, dict) and res.get("hasMore") is False) or len(batch) < self.log_page_size:
                        break
                    offset += self.log_page_size
                if log_rows:
                    logs[log_type] = pd.DataFrame(log_rows)

            exp_stats: dict[str, Any] | None = None
            if package.mode == "experiment":
                exp_stats = self._call_tool(
                    client,
                    "get_experiment_results",
                    {"experimentPath": exp_path, "offset": 0, "limit": 200},
                )

            return SimioRawResult(
                outputs=outputs,
                logs=logs,
                experiment_stats=exp_stats if isinstance(exp_stats, dict) else None,
                metadata={
                    "transport": self.transport_name,
                    "model_path": model_path,
                    "mode": package.mode,
                    "use_planning_logs": use_plan,
                },
            )

        if self._injected_client is not None:
            return _run_with_client(self._injected_client)
        with httpx.Client(timeout=self.timeout_seconds) as client:
            return _run_with_client(client)


def _write_df(df: pd.DataFrame, path: Path, fmt: Literal["csv", "json"], keep_index: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        if keep_index and not df.empty:
            recs = json.loads(df.reset_index().to_json(orient="records", date_format="iso"))
        else:
            recs = _df_to_json_records(df)
        path.write_text(json.dumps(recs, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        df.to_csv(path, index=keep_index, encoding="utf-8-sig")


def _read_df(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".json":
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for key in ("rows", "items", "records", "data"):
                if isinstance(raw.get(key), list):
                    raw = raw[key]
                    break
        return pd.DataFrame(raw if isinstance(raw, list) else [])
    return pd.read_csv(path)


class SimioFileTransport:
    """通道 2A：基于 CSV / JSON 标准数据表目录的离线解耦传输层。"""

    transport_name = "SIMIO_FILE"

    def __init__(
        self,
        exchange_root: Path | str,
        file_format: Literal["csv", "json"] = "csv",
        auto_collect_if_present: bool = True,
    ) -> None:
        self.exchange_root = Path(exchange_root)
        self.file_format: Literal["csv", "json"] = file_format
        self.auto_collect_if_present = auto_collect_if_present

    def export_package(self, package: SimioIsa95Package) -> Path:
        """物化 ``<exchange_root>/<run_id>/in/*``、``manifest.json`` 与空 ``out/`` 目录。"""
        run_dir = self.exchange_root / package.run_id
        in_dir = run_dir / "in"
        out_dir = run_dir / "out"
        in_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)

        ext = "json" if self.file_format == "json" else "csv"
        for tbl_name, df in package.tables.items():
            _write_df(df, in_dir / f"{tbl_name}.{ext}", self.file_format, keep_index=False)

        _write_df(package.changeover_matrix, in_dir / f"ChangeoverMatrix.{ext}", self.file_format, keep_index=True)

        manifest = package.to_manifest()
        manifest["file_format"] = self.file_format
        (run_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return run_dir

    def collect_outputs(self, run_dir: Path | str, expected_run_id: str | None = None) -> SimioRawResult:
        """从 ``<run_dir>/out/`` 读取 Simio 导出的输出表与原生日志（兼容 csv/json 与 logs 子目录）。"""
        rdir = Path(run_dir)
        out_dir = rdir / "out"
        if not out_dir.is_dir():
            raise SimioTransportError(f"缺少 Simio 输出目录: {out_dir}")

        manifest_path = rdir / "manifest.json"
        manifest: dict[str, Any] = {}
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if expected_run_id and str(manifest.get("run_id", "")) != expected_run_id:
                raise SimioTransportError(
                    f"manifest run_id={manifest.get('run_id')} 与预期 {expected_run_id} 不一致"
                )

        outputs: dict[str, pd.DataFrame] = {}
        for name in ("ManufacturingOrdersOutput", "ManufacturingOrders", "Routings"):
            for ext in ("csv", "json"):
                fp = out_dir / f"{name}.{ext}"
                if fp.is_file():
                    outputs[name] = _read_df(fp)
                    break

        logs: dict[str, pd.DataFrame] = {}
        search_dirs = [out_dir / "logs", out_dir]
        for log_type in ISA95_LOG_TYPES:
            for sdir in search_dirs:
                if not sdir.is_dir():
                    continue
                found = False
                for ext in ("csv", "json"):
                    fp = sdir / f"{log_type}.{ext}"
                    if fp.is_file():
                        logs[log_type] = _read_df(fp)
                        found = True
                        break
                if found:
                    break

        exp_stats: dict[str, Any] | None = None
        exp_fp = out_dir / "ExperimentResults.json"
        if exp_fp.is_file():
            exp_stats = json.loads(exp_fp.read_text(encoding="utf-8"))

        return SimioRawResult(
            outputs=outputs,
            logs=logs,
            experiment_stats=exp_stats,
            metadata={"transport": self.transport_name, "run_dir": str(rdir), "manifest": manifest},
        )

    def execute(self, package: SimioIsa95Package) -> SimioRawResult:
        run_dir = self.export_package(package)
        out_dir = run_dir / "out"
        has_output = any(
            (out_dir / f"{tbl}.{ext}").is_file()
            for tbl in ("ManufacturingOrdersOutput", "Routings", "ManufacturingOrders")
            for ext in ("csv", "json")
        )
        if self.auto_collect_if_present and has_output:
            return self.collect_outputs(run_dir, expected_run_id=package.run_id)
        raise SimioAwaitingExternalRunError(
            f"已导出 Simio ISA-95 输入包至 {run_dir / 'in'}，请在 Simio 运行后将结果导出至 {out_dir}",
            in_dir=run_dir / "in",
            out_dir=out_dir,
            run_id=package.run_id,
        )


class SimioExchangeStore:
    """通道 2B 辅助存储（同时供 FastAPI ``/api/simio/*`` 与 ``SimioWebApiTransport`` 复用）。"""

    def __init__(self, exchange_root: Path | str) -> None:
        self.exchange_root = Path(exchange_root)
        self.file_transport = SimioFileTransport(self.exchange_root, file_format="json")

    def stage_package(
        self,
        package: SimioIsa95Package,
        bundle_case_dir: Path | None = None,
        orders: pd.DataFrame | None = None,
    ) -> dict[str, Any]:
        run_dir = self.file_transport.export_package(package)
        # 同时落盘标准订单与 manifest 元信息，便于后续 finalize 无状态重建校验
        if orders is not None:
            _write_df(orders, run_dir / "plant_production_orders.json", "json", keep_index=False)
        manifest = self.get_manifest(package.run_id)
        if bundle_case_dir is not None:
            manifest["case_dir"] = str(bundle_case_dir)
            (run_dir / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        return manifest

    def get_run_dir(self, run_id: str) -> Path:
        clean_id = _safe_table_filename(run_id)
        rdir = self.exchange_root / clean_id
        if not rdir.is_dir():
            raise SimioTransportError(f"未找到 Simio 交换批次: {run_id}")
        return rdir

    def get_manifest(self, run_id: str) -> dict[str, Any]:
        rdir = self.get_run_dir(run_id)
        fp = rdir / "manifest.json"
        if not fp.is_file():
            raise SimioTransportError(f"批次 {run_id} 缺少 manifest.json")
        return dict(json.loads(fp.read_text(encoding="utf-8")))

    def read_table_page(
        self,
        run_id: str,
        table_name: str,
        offset: int = 0,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        rdir = self.get_run_dir(run_id)
        safe_name = _safe_table_filename(table_name)
        in_dir = rdir / "in"
        fp_json = in_dir / f"{safe_name}.json"
        fp_csv = in_dir / f"{safe_name}.csv"
        if fp_json.is_file():
            rows = json.loads(fp_json.read_text(encoding="utf-8"))
        elif fp_csv.is_file():
            rows = _df_to_json_records(pd.read_csv(fp_csv))
        else:
            raise SimioTransportError(f"批次 {run_id} 不存在输入表: {table_name}")
        if not isinstance(rows, list):
            return []
        start = max(0, int(offset))
        end = start + max(1, int(limit))
        return rows[start:end]

    def save_output_artifact(
        self,
        run_id: str,
        artifact_name: str,
        rows: list[dict[str, Any]],
    ) -> Path:
        rdir = self.get_run_dir(run_id)
        safe_name = _safe_table_filename(artifact_name)
        out_dir = rdir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"{safe_name}.json"
        target.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    def load_staged_orders(self, run_id: str) -> pd.DataFrame:
        rdir = self.get_run_dir(run_id)
        fp = rdir / "plant_production_orders.json"
        if not fp.is_file():
            return pd.DataFrame()
        return _read_df(fp)

    def load_raw_result(self, run_id: str) -> SimioRawResult:
        rdir = self.get_run_dir(run_id)
        return self.file_transport.collect_outputs(rdir, expected_run_id=run_id)


class SimioWebApiTransport:
    """通道 2B：对接 Anylo ``/api/simio/*`` 的跨机拉推传输封装。"""

    transport_name = "SIMIO_WEB_API"

    def __init__(
        self,
        exchange_root: Path | str,
        auto_collect_if_present: bool = True,
    ) -> None:
        self.store = SimioExchangeStore(exchange_root)
        self.auto_collect_if_present = auto_collect_if_present

    def execute(self, package: SimioIsa95Package) -> SimioRawResult:
        self.store.stage_package(package)
        rdir = self.store.get_run_dir(package.run_id)
        out_dir = rdir / "out"
        has_output = any(
            (out_dir / f"{tbl}.{ext}").is_file()
            for tbl in ("ManufacturingOrdersOutput", "Routings", "ManufacturingOrders")
            for ext in ("csv", "json")
        )
        if self.auto_collect_if_present and has_output:
            return self.store.load_raw_result(package.run_id)
        raise SimioAwaitingExternalRunError(
            f"已在交换区暂存 Web API 批次 {package.run_id}，等待远端 Simio Web API Exporter 回传结果至 {out_dir}",
            in_dir=rdir / "in",
            out_dir=out_dir,
            run_id=package.run_id,
        )
