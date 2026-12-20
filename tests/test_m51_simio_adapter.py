"""阶段 5 M5.1：Simio ISA-95 映射核、MCP/File/WebAPI 双通道、热切换与跨层守恒单元测试。"""

from __future__ import annotations

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from engine.adapters import (
    ISA95_INPUT_TABLES,
    SIMIO_CONTRACT_VERSION,
    PythonShopfloorAdapter,
    SimioAwaitingExternalRunError,
    SimioContractError,
    SimioFileTransport,
    SimioIsa95Package,
    SimioMcpTransport,
    SimioRawResult,
    SimioSafetyGateError,
    SimioShopfloorAdapter,
    build_isa95_package,
    compare_l1_l2_feedback,
    parse_isa95_outputs,
)
from engine.adapters._calendar import resolve_tz, to_aware_dt
from engine.contracts import validate_canonical_dataset
from engine.orchestrator import run_fast_loop
from engine.scenario_loader import CaseBundle, load_case_scenario
from engine.solvers import solve_interplant_fast
from engine.storage import sync_case_to_db
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def _make_sample_orders(bundle: CaseBundle, run_id: str) -> pd.DataFrame:
    fast = solve_interplant_fast(bundle=bundle, run_id=run_id, seed=42)
    return fast.plant_orders_df


def _simulate_outputs_from_package(
    pkg: SimioIsa95Package,
    bundle: CaseBundle,
    orders: pd.DataFrame,
    use_plan_suffix: bool = True,
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """按给定 ISA-95 输入包构造合乎物理与时间守恒的模拟 Simio 输出表与日志。"""
    tz = resolve_tz(bundle.manifest.timezone)
    line_ids = [str(x) for x in bundle.production_lines["line_id"].tolist()]
    lines_by_fac: dict[str, list[str]] = {}
    for _, lr in bundle.production_lines.iterrows():
        lines_by_fac.setdefault(str(lr["factory_id"]), []).append(str(lr["line_id"]))

    mo_out_rows: list[dict[str, Any]] = []
    res_usage_rows: list[dict[str, Any]] = []
    res_state_rows: list[dict[str, Any]] = []
    constraint_rows: list[dict[str, Any]] = []
    mat_usage_rows: list[dict[str, Any]] = []

    cursor_by_line = {lid: to_aware_dt(bundle.manifest.horizon_start, tz) for lid in line_ids}
    sfx = "_Plan" if use_plan_suffix else ""

    for idx, (_, ord_row) in enumerate(orders.iterrows()):
        wo_id = str(ord_row["wo_id"])
        fid = str(ord_row["factory_id"])
        qty = float(ord_row["planned_qty"])
        est_dt = to_aware_dt(ord_row["earliest_start_at"], tz)
        cand_lines = lines_by_fac.get(fid, line_ids)
        lid = cand_lines[idx % len(cand_lines)]
        start_dt = max(est_dt, cursor_by_line[lid])
        # 为第 0~4 单依次构造不同延误原因，覆盖全部 5 类归因编码
        setup_m = 20.0 if idx % 2 == 1 else 0.0
        proc_m = max(15.0, qty * 0.25)
        finish_dt = start_dt + timedelta(minutes=setup_m + proc_m)
        cursor_by_line[lid] = finish_dt

        mo_out_rows.append(
            {
                f"OrderId{sfx}": wo_id,
                f"RoutingKey{sfx}": f"{ord_row['sku_id']}@{lid}",
                f"ScheduledResource{sfx}": lid,
                f"ScheduledStartTime{sfx}": start_dt.isoformat(),
                f"ScheduledEndTime{sfx}": finish_dt.isoformat(),
                f"ScheduledQuantity{sfx}": qty,
                "RunId": pkg.run_id,
            }
        )
        if setup_m > 0:
            res_usage_rows.append(
                {
                    "ResourceName": lid,
                    "OrderId": wo_id,
                    "UsageType": "Setup",
                    "StartTime": start_dt.isoformat(),
                    "DurationMinutes": setup_m,
                }
            )
        if idx == 0:
            res_state_rows.append(
                {
                    "ResourceName": lid,
                    "OrderId": wo_id,
                    "StateName": "Failed",
                    "StartTime": start_dt.isoformat(),
                    "DurationMinutes": 30.0,
                }
            )
        elif idx == 1:
            mat_usage_rows.append(
                {
                    "OrderId": wo_id,
                    "MaterialName": str(ord_row["sku_id"]),
                    "Status": "WaitingMaterial",
                    "ShortageQuantity": 5.0,
                }
            )
        elif idx == 2:
            constraint_rows.append(
                {
                    "OrderId": wo_id,
                    "ConstraintType": "WIPBufferBlocked",
                    "WaitMinutes": 15.0,
                }
            )

    cap_rows = []
    for _, lr in bundle.production_lines.iterrows():
        lid = str(lr["line_id"])
        nom = round(float(lr["daily_shift_hours"]) * 7.0, 4)
        for wk in range(1, bundle.manifest.horizon_weeks + 1):
            cap_rows.append({"ResourceName": lid, "PeriodId": f"W{wk:02d}", "NominalHours": nom})

    outputs = {"ManufacturingOrdersOutput": pd.DataFrame(mo_out_rows)}
    logs = {
        "ResourceUsage": pd.DataFrame(res_usage_rows),
        "ResourceState": pd.DataFrame(res_state_rows),
        "ResourceCapacity": pd.DataFrame(cap_rows),
        "Constraint": pd.DataFrame(constraint_rows),
        "MaterialUsage": pd.DataFrame(mat_usage_rows),
    }
    return outputs, logs


def test_isa95_forward_and_reverse_mapping_and_validation() -> None:
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _make_sample_orders(bundle, "RUN_MAP_TEST").head(12).copy()

    wip_df = pd.DataFrame(
        [
            {
                "OrderId": str(orders["wo_id"].iloc[0]),
                "CurrentRouteNumber": 1,
                "CurrentResource": str(bundle.production_lines["line_id"].iloc[0]),
                "FractionOfSetupCompleted": 0.5,
                "CompletedQuantity": 10.0,
                "AccruedCost": 120.0,
            }
        ]
    )
    pkg_prod = build_isa95_package(
        bundle,
        orders,
        {"run_id": "RUN_MAP_TEST", "mode": "plan", "routing_mode": "product", "wip_snapshot": wip_df},
    )
    assert tuple(pkg_prod.tables.keys()) == ISA95_INPUT_TABLES
    assert {"TraceId", "RunId", "FactoryId"}.issubset(set(pkg_prod.tables["ManufacturingOrders"].columns))
    assert "MaterialName" in pkg_prod.tables["Routings"].columns
    assert len(pkg_prod.tables["WorkInProcess"]) == 1
    assert not pkg_prod.changeover_matrix.empty
    for sku in pkg_prod.changeover_matrix.index:
        assert float(pkg_prod.changeover_matrix.loc[sku, sku]) == 0.0

    # 验证 order 模式按单展开路由
    pkg_order = build_isa95_package(
        bundle,
        orders.head(3),
        {"run_id": "RUN_ORDER_MODE", "mode": "sim", "routing_mode": "order"},
    )
    assert {"OrderId", "OperationNumber"}.issubset(set(pkg_order.tables["Routings"].columns))

    outputs, logs = _simulate_outputs_from_package(pkg_prod, bundle, orders, use_plan_suffix=True)
    wo_fb, cap_fb = parse_isa95_outputs(pkg_prod, outputs, logs, bundle, orders)

    assert len(wo_fb) == len(orders)
    assert set(wo_fb["adapter_level"]) == {"L2_EXTERNAL"}
    reasons = wo_fb["delay_reason_code"].tolist()
    assert reasons[0] == "BREAKDOWN"
    assert reasons[1] == "MATERIAL_SHORT"
    assert reasons[2] == "WIP_BLOCK"
    assert "CHANGEOVER" in reasons or "NONE" in reasons
    assert (cap_fb["effective_cap_ratio"] > 0.0).all()
    assert (cap_fb["effective_cap_ratio"] <= 1.0).all()

    # 负向测试：RunId 不一致 & 缺少工单均应报错
    bad_outputs = {
        "ManufacturingOrdersOutput": outputs["ManufacturingOrdersOutput"].assign(RunId="WRONG_RUN_ID")
    }
    with pytest.raises(SimioContractError, match="RunId"):
        parse_isa95_outputs(pkg_prod, bad_outputs, logs, bundle, orders)

    missing_wo_outputs = {
        "ManufacturingOrdersOutput": outputs["ManufacturingOrdersOutput"].iloc[:-1].copy()
    }
    with pytest.raises(SimioContractError, match="缺少输入工单"):
        parse_isa95_outputs(pkg_prod, missing_wo_outputs, logs, bundle, orders)


def test_mcp_transport_safety_gate_and_three_modes() -> None:
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _make_sample_orders(bundle, "RUN_MCP_TEST").head(6).copy()

    # 1. 安全门禁拦截：未声明契约版本或模型名不匹配 -> 零写表零运行零保存
    gate_calls: list[str] = []

    def _gate_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        method = body["method"]
        if method == "notifications/initialized":
            return httpx.Response(202, json={})
        if method == "initialize":
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": "sess-gate"},
                json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2024-11-05"}},
            )
        tool = body["params"]["name"]
        gate_calls.append(tool)
        if tool == "get_active_model":
            payload = {"active": True, "model": {"name": "Model", "path": "/Project/Model", "description": "Unrelated Project"}}
        elif tool == "get_properties":
            payload = {"properties": []}
        else:
            payload = {}
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": json.dumps(payload)}]}},
        )

    client_gate = httpx.Client(transport=httpx.MockTransport(_gate_handler))
    tp_gate = SimioMcpTransport(http_client=client_gate, poll_interval_seconds=0.0)
    pkg_gate = build_isa95_package(bundle, orders, {"run_id": "RUN_MCP_GATE", "mode": "plan"})
    with pytest.raises(SimioSafetyGateError, match="AnyloContractVersion"):
        tp_gate.execute(pkg_gate)
    assert gate_calls == ["get_active_model", "get_properties"]

    # 2. 三模式完整闭环（SSE + 分页 get_table_data/query_log + 零 save 调用）
    for mode, expected_run_tool, expect_plan_flag in (
        ("plan", "run_model_plan", True),
        ("sim", "fast_forward_model", False),
        ("experiment", "run_experiment", False),
    ):
        pkg = build_isa95_package(bundle, orders, {"run_id": f"RUN_{mode}", "mode": mode})
        outputs, logs = _simulate_outputs_from_package(pkg, bundle, orders, use_plan_suffix=(mode == "plan"))
        mo_records = json.loads(outputs["ManufacturingOrdersOutput"].to_json(orient="records"))
        ru_records = json.loads(logs["ResourceUsage"].to_json(orient="records")) if not logs["ResourceUsage"].empty else []
        rc_records = json.loads(logs["ResourceCapacity"].to_json(orient="records"))
        called_tools: list[tuple[str, dict[str, Any]]] = []

        def _mcp_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            method = body["method"]
            if method == "notifications/initialized":
                return httpx.Response(202, json={})
            if method == "initialize":
                sse = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': body['id'], 'result': {'protocolVersion': '2024-11-05'}})}\n\n"
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream", "Mcp-Session-Id": f"sess-{mode}"},
                    text=sse,
                )
            tool = body["params"]["name"]
            args = body["params"].get("arguments", {})
            called_tools.append((tool, args))

            if tool == "get_active_model":
                res_obj: Any = {"active": True, "model": {"name": "Model", "path": "/Project/Model", "description": "Anylo Reference"}}
            elif tool == "get_properties":
                res_obj = [{"name": "AnyloContractVersion", "value": SIMIO_CONTRACT_VERSION}]
            elif tool == "get_diagnostics":
                res_obj = {"errors": [], "errorCount": 0}
            elif tool in ("get_run_status", "get_experiment_run_status"):
                res_obj = {"isRunning": False, "isInRunMode": False, "status": "Completed"}
            elif tool == "get_table_data":
                off = int(args.get("offset", 0))
                lim = int(args.get("limit", 100))
                if str(args.get("path", "")).endswith("/ManufacturingOrdersOutput"):
                    res_obj = {"rows": mo_records[off : off + lim]}
                else:
                    res_obj = {"rows": []}
            elif tool == "query_log":
                off = int(args.get("offset", 0))
                lim = int(args.get("limit", 100))
                lt = args.get("logType")
                if lt == "ResourceUsage":
                    res_obj = {"rows": ru_records[off : off + lim]}
                elif lt == "ResourceCapacity":
                    res_obj = {"rows": rc_records[off : off + lim]}
                else:
                    res_obj = {"rows": []}
            elif tool == "get_experiment_results":
                res_obj = {"scenarios": [{"name": "Scenario1", "responses": {"Cost": 100.0}}]}
            else:
                res_obj = {"ok": True}

            sse = f"data: {json.dumps({'jsonrpc': '2.0', 'id': body['id'], 'result': {'content': [{'type': 'text', 'text': json.dumps(res_obj)}]}})}\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=sse)

        client = httpx.Client(transport=httpx.MockTransport(_mcp_handler))
        # table_page_size=2、log_page_size=2 强制触发多页分页
        transport = SimioMcpTransport(
            http_client=client,
            poll_interval_seconds=0.0,
            table_page_size=2,
            log_page_size=2,
        )
        adapter = SimioShopfloorAdapter(transport=transport, default_mode=mode)  # type: ignore[arg-type]
        wo_fb, cap_fb = adapter.run_schedule(orders, {"bundle": bundle, "run_id": pkg.run_id})

        assert len(wo_fb) == len(orders)
        assert not cap_fb.empty
        tool_names = [t for t, _ in called_tools]
        assert expected_run_tool in tool_names
        assert not any("save" in t.lower() for t in tool_names)

        tbl_calls = [a for t, a in called_tools if t == "get_table_data" and a["path"].endswith("ManufacturingOrdersOutput")]
        assert len(tbl_calls) >= 2  # 验证分页确实发生
        assert all(a["getPlanningData"] is expect_plan_flag for a in tbl_calls)
        log_calls = [a for t, a in called_tools if t == "query_log"]
        assert all(a["usePlanningLogs"] is expect_plan_flag for a in log_calls)


def test_file_transport_and_orchestrator_hot_swap(tmp_path: Path) -> None:
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _make_sample_orders(bundle, "RUN_FILE_TEST").head(8).copy()

    # 1. CSV/JSON 文件包导出与空 out/ 拦截
    adapter = SimioShopfloorAdapter(exchange_root=tmp_path)
    pkg, run_dir = adapter.export_for_simio(bundle, orders, tmp_path, run_id="RUN_FILE_TEST", file_format="csv")
    assert (run_dir / "manifest.json").is_file()
    for tbl in ISA95_INPUT_TABLES:
        assert (run_dir / "in" / f"{tbl}.csv").is_file()
    assert (run_dir / "in" / "ChangeoverMatrix.csv").is_file()

    file_tp = SimioFileTransport(tmp_path, file_format="csv", auto_collect_if_present=True)
    with pytest.raises(SimioAwaitingExternalRunError) as exc_info:
        file_tp.execute(pkg)
    assert exc_info.value.in_dir == run_dir / "in"
    assert exc_info.value.out_dir == run_dir / "out"

    # 写入模拟输出 CSV 与 JSON 日志并回收
    outputs, logs = _simulate_outputs_from_package(pkg, bundle, orders, use_plan_suffix=True)
    outputs["ManufacturingOrdersOutput"].to_csv(run_dir / "out" / "ManufacturingOrdersOutput.csv", index=False)
    (run_dir / "out" / "logs").mkdir(parents=True, exist_ok=True)
    for lname, ldf in logs.items():
        if not ldf.empty:
            ldf.to_csv(run_dir / "out" / "logs" / f"{lname}.csv", index=False)

    wo_l2, cap_l2, _ = adapter.collect_simio_feedback(bundle, orders, run_dir)
    assert len(wo_l2) == len(orders)

    # 与 L1 对账对比
    l1_wo, l1_cap = PythonShopfloorAdapter().run_schedule(orders, {"bundle": bundle, "run_id": "RUN_L1_CMP"})
    cmp_res = compare_l1_l2_feedback(l1_wo, l1_cap, wo_l2, cap_l2)
    assert "deltas" in cmp_res and len(cmp_res["line_diffs"]) == len(bundle.production_lines)

    # 2. 将 SimioShopfloorAdapter 热插拔注入 orchestrator.run_fast_loop（不改上层任何代码）
    class _DynamicSimTransport:
        transport_name = "SIMIO_DYNAMIC_TEST"

        def execute(self, package: SimioIsa95Package) -> SimioRawResult:
            mo = package.tables["ManufacturingOrders"]
            dyn_orders = pd.DataFrame(
                [
                    {
                        "wo_id": r["OrderId"],
                        "trace_id": r["TraceId"],
                        "factory_id": r["FactoryId"],
                        "sku_id": r["MaterialName"],
                        "planned_qty": r["Quantity"],
                        "earliest_start_at": r["ReleaseDate"],
                        "shopfloor_due_at": r["DueDate"],
                    }
                    for r in mo.to_dict("records")
                ]
            )
            outs, lgs = _simulate_outputs_from_package(package, bundle, dyn_orders, use_plan_suffix=True)
            return SimioRawResult(outputs=outs, logs=lgs)

    l2_adapter = SimioShopfloorAdapter(transport=_DynamicSimTransport())
    fl_res = run_fast_loop(bundle=bundle, shopfloor_adapter=l2_adapter, max_iters=2, validate_contracts=False)
    assert len(fl_res.iterations) == 2
    assert set(fl_res.wo_feedback_df["adapter_level"]) == {"L2_EXTERNAL"}

    # 用 validate_canonical_dataset 做全套 6 项跨层契约强校验
    with tempfile.TemporaryDirectory() as td:
        troot = Path(td)
        cdir, rdir = troot / "c", troot / "r"
        cdir.mkdir()
        rdir.mkdir()
        bundle.sites.to_csv(cdir / "sites.csv", index=False)
        bundle.products.to_csv(cdir / "products.csv", index=False)
        fl_res.orders_trace_df.to_csv(cdir / "orders_trace.csv", index=False)
        fl_res.plant_orders_df.to_csv(cdir / "plant_production_orders.csv", index=False)
        fl_res.wo_feedback_df.to_csv(cdir / "shopfloor_wo_feedback.csv", index=False)
        fl_res.capacity_feedback_df.to_csv(cdir / "shopfloor_capacity_feedback.csv", index=False)
        fl_res.interplant_flows_df.to_csv(cdir / "interplant_and_dc_flows.csv", index=False)
        fl_res.lastmile_schedule_df.to_csv(cdir / "lastmile_schedule_and_constraints.csv", index=False)
        bundle.transport_lanes.to_csv(rdir / "transport_lanes_and_rates.csv", index=False)
        bundle.bom.to_csv(rdir / "bom.csv", index=False)
        bundle.supplier_catalog.to_csv(rdir / "supplier_catalog.csv", index=False)
        rep = validate_canonical_dataset(cdir, rdir)
        assert rep.passed, rep.errors


def test_web_api_simio_stage_pull_push_finalize(tmp_path: Path) -> None:
    db_path = tmp_path / "project.sqlite"
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    sync_case_to_db(SANDBOX_CASE, db_path, ["baseline"])

    cfg = AppConfig(
        root_dir=ROOT_DIR,
        project_db=db_path,
        cases_dir=ROOT_DIR / "cases",
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "no_ui",
        auto_bootstrap=False,
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        # 1. Stage
        st_resp = client.post(
            "/api/simio/runs/stage",
            json={
                "project_id": bundle.manifest.case_id,
                "scenario_id": bundle.scenario_id,
                "run_id": "SIMIO_API_E2E",
                "mode": "plan",
            },
        )
        assert st_resp.status_code == 200, st_resp.text
        st_data = st_resp.json()
        assert st_data["run_id"] == "SIMIO_API_E2E"
        total_orders = st_data["manifest"]["input_tables"]["ManufacturingOrders"]
        assert total_orders > 0

        # 1b. GET /api/simio/runs 应列出该暂存批次且初始 has_outputs=False
        list_resp = client.get("/api/simio/runs")
        assert list_resp.status_code == 200
        listed = {r["run_id"]: r for r in list_resp.json()["runs"]}
        assert "SIMIO_API_E2E" in listed
        assert listed["SIMIO_API_E2E"]["has_outputs"] is False
        assert listed["SIMIO_API_E2E"]["table_row_counts"]["ManufacturingOrders"] == total_orders

        # 2. 分页拉取全部 ManufacturingOrders 直至返回 []
        pulled: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = client.get(f"/api/simio/runs/SIMIO_API_E2E/tables/ManufacturingOrders?offset={offset}&limit=50")
            assert page.status_code == 200
            rows = page.json()
            if not rows:
                break
            pulled.extend(rows)
            offset += 50
        assert len(pulled) == total_orders

        # 3. 按 Web API Data Exporter 格式推送结果与日志
        orders_df = pd.DataFrame(
            [
                {
                    "wo_id": r["OrderId"],
                    "trace_id": r["TraceId"],
                    "factory_id": r["FactoryId"],
                    "sku_id": r["MaterialName"],
                    "planned_qty": r["Quantity"],
                    "earliest_start_at": r["ReleaseDate"],
                    "shopfloor_due_at": r["DueDate"],
                }
                for r in pulled
            ]
        )
        pkg = build_isa95_package(bundle, orders_df, {"run_id": "SIMIO_API_E2E", "mode": "plan"})
        outs, lgs = _simulate_outputs_from_package(pkg, bundle, orders_df, use_plan_suffix=True)

        p1 = client.post(
            "/api/simio/runs/SIMIO_API_E2E/outputs/ManufacturingOrdersOutput",
            json=json.loads(outs["ManufacturingOrdersOutput"].to_json(orient="records")),
        )
        assert p1.status_code == 200 and p1.json()["rows_saved"] == total_orders

        for lname in ("ResourceUsage", "ResourceCapacity"):
            if not lgs[lname].empty:
                pl = client.post(
                    f"/api/simio/runs/SIMIO_API_E2E/outputs/{lname}",
                    json={"rows": json.loads(lgs[lname].to_json(orient="records"))},
                )
                assert pl.status_code == 200

        # 4. 输出推送后 GET /api/simio/runs 应标记 has_outputs=True
        list_resp_after = client.get("/api/simio/runs")
        assert list_resp_after.status_code == 200
        listed_after = {r["run_id"]: r for r in list_resp_after.json()["runs"]}
        assert listed_after["SIMIO_API_E2E"]["has_outputs"] is True

        # 5. Finalize 落库并对比 L1
        fin = client.post("/api/simio/runs/SIMIO_API_E2E/finalize", json={"compare_l1": True})
        assert fin.status_code == 200, fin.text
        fin_data = fin.json()
        assert fin_data["backend"] == "L2_SIMIO"
        assert fin_data["wo_rows"] == total_orders
        assert fin_data["l1_vs_l2"] is not None

        # 验证 /api/runs 与 /api/analytics/shopfloor 可直接消费 L2_SIMIO 记录
        runs_resp = client.get("/api/runs?backend=L2_SIMIO")
        assert runs_resp.status_code == 200
        assert any(r["run_id"] == "SIMIO_API_E2E" for r in runs_resp.json()["runs"])

        sf_resp = client.get("/api/analytics/shopfloor?run_ids=SIMIO_API_E2E")
        assert sf_resp.status_code == 200
        assert len(sf_resp.json()["runs"]) == 1
        assert sf_resp.json()["runs"][0]["backend"] == "L2_SIMIO"


def test_web_api_simio_run_mcp_and_safety_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "project.sqlite"
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    sync_case_to_db(SANDBOX_CASE, db_path, ["baseline"])

    cfg = AppConfig(
        root_dir=ROOT_DIR,
        project_db=db_path,
        cases_dir=ROOT_DIR / "cases",
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "no_ui",
        auto_bootstrap=False,
    )
    app = create_app(cfg)

    def _raise_gate(self: SimioMcpTransport, package: SimioIsa95Package) -> SimioRawResult:
        raise SimioSafetyGateError("安全门禁拦截: 契约版本不匹配")

    monkeypatch.setattr(SimioMcpTransport, "execute", _raise_gate)
    with TestClient(app) as client:
        r409 = client.post(
            "/api/simio/runs/run-mcp",
            json={
                "project_id": bundle.manifest.case_id,
                "scenario_id": bundle.scenario_id,
                "max_orders": 6,
            },
        )
        assert r409.status_code == 409
        assert "安全门禁拦截" in r409.json()["detail"]

    def _mock_execute(self: SimioMcpTransport, package: SimioIsa95Package) -> SimioRawResult:
        mo = package.tables["ManufacturingOrders"]
        sub_orders = pd.DataFrame(
            [
                {
                    "wo_id": r["OrderId"],
                    "trace_id": r["TraceId"],
                    "factory_id": r["FactoryId"],
                    "sku_id": r["MaterialName"],
                    "planned_qty": r["Quantity"],
                    "earliest_start_at": r["ReleaseDate"],
                    "shopfloor_due_at": r["DueDate"],
                }
                for r in mo.to_dict("records")
            ]
        )
        outs, lgs = _simulate_outputs_from_package(package, bundle, sub_orders, use_plan_suffix=True)
        return SimioRawResult(outputs=outs, logs=lgs)

    monkeypatch.setattr(SimioMcpTransport, "execute", _mock_execute)
    with TestClient(app) as client:
        r200 = client.post(
            "/api/simio/runs/run-mcp",
            json={
                "project_id": bundle.manifest.case_id,
                "scenario_id": bundle.scenario_id,
                "run_id": "SIMIO_MCP_TEST_UI",
                "max_orders": 6,
                "compare_l1": True,
                "persist": True,
            },
        )
        assert r200.status_code == 200, r200.text
        data = r200.json()
        assert data["run_id"] == "SIMIO_MCP_TEST_UI"
        assert data["backend"] == "L2_SIMIO"
        assert data["orders_count"] == 6
        assert data["wo_rows"] == 6
        assert data["l1_vs_l2"] is not None

        runs_resp = client.get("/api/runs?backend=L2_SIMIO")
        assert any(r["run_id"] == "SIMIO_MCP_TEST_UI" for r in runs_resp.json()["runs"])


@pytest.mark.simio_live
def test_simio_live_mcp_readonly_safety_gate() -> None:
    """只读实连验证：检查本机 localhost:51310 安全门禁绝不会污染未声明契约的模型。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _make_sample_orders(bundle, "RUN_LIVE_SMOKE").head(2)
    tp = SimioMcpTransport(expected_contract_version="__NO_SUCH_VERSION__")
    pkg = build_isa95_package(bundle, orders, {"run_id": "RUN_LIVE_SMOKE"})
    with pytest.raises(SimioSafetyGateError):
        tp.execute(pkg)
