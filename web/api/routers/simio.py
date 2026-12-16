"""Simio Web API 数据连接器与 L2 车间结果落库路由（``/api/simio/*``）。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
import pandas as pd
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.adapters import (
    PythonShopfloorAdapter,
    SimioContractError,
    SimioExchangeStore,
    SimioMcpTransport,
    SimioSafetyGateError,
    SimioShopfloorAdapter,
    SimioTransportError,
    build_isa95_package,
    compare_l1_l2_feedback,
    parse_isa95_outputs,
)
from engine.solvers import solve_interplant_fast
from engine.storage.models import PlantProductionOrderRow
from engine.storage.repository import load_bundle_from_db, save_shopfloor_run_to_db
from web.api.config import AppConfig
from web.api.deps import get_app_config, get_db_session

router = APIRouter(prefix="/simio", tags=["simio"])


class StageSimioRunRequest(BaseModel):
    project_id: str
    scenario_id: str
    run_id: str | None = None
    source_run_id: str | None = None
    mode: Literal["plan", "sim", "experiment"] = "plan"
    routing_mode: Literal["product", "order"] = "product"


class FinalizeSimioRunRequest(BaseModel):
    compare_l1: bool = True


class RunSimioMcpRequest(BaseModel):
    project_id: str
    scenario_id: str
    run_id: str | None = None
    source_run_id: str | None = None
    endpoint_url: str = "http://localhost:51310/"
    mode: Literal["plan", "sim", "experiment"] = "plan"
    routing_mode: Literal["product", "order"] = "product"
    expected_contract_version: str = "1.0"
    expected_model_name: str | None = None
    max_orders: int | None = Field(default=None, ge=1, le=5000)
    compare_l1: bool = True
    persist: bool = True


def _get_store(cfg: AppConfig) -> SimioExchangeStore:
    return SimioExchangeStore(cfg.exports_dir / "simio_exchange")


def _load_or_build_orders(
    bundle: Any,
    run_id: str,
    source_run_id: str | None,
    session: Session,
    max_orders: int | None = None,
) -> pd.DataFrame:
    """从现有 L1 工单批次读取或实时生成待下发至 Simio 的标准生产工单。"""
    if source_run_id:
        db_orders = session.scalars(
            select(PlantProductionOrderRow).where(PlantProductionOrderRow.run_id == source_run_id)
        ).all()
        if not db_orders:
            raise HTTPException(status_code=404, detail=f"未找到源工单批次: {source_run_id}")
        orders_df = pd.DataFrame(
            [
                {
                    "run_id": run_id,
                    "wo_id": o.wo_id,
                    "trace_id": o.trace_id,
                    "factory_id": o.factory_id,
                    "sku_id": o.sku_id,
                    "planned_qty": o.qty,
                    "earliest_start_at": o.release_at,
                    "shopfloor_due_at": o.due_at,
                    "priority": o.priority,
                    "iteration_round": 0,
                }
                for o in db_orders
            ]
        )
    else:
        fast_res = solve_interplant_fast(bundle=bundle, run_id=run_id, seed=42)
        orders_df = fast_res.plant_orders_df

    if max_orders is not None and len(orders_df) > max_orders:
        return orders_df.head(max_orders).copy()
    return orders_df


def _collect_output_files(out_dir: Path) -> list[str]:
    if not out_dir.is_dir():
        return []
    files: list[str] = []
    for p in sorted(out_dir.iterdir()):
        if p.is_file():
            files.append(p.name)
    logs_dir = out_dir / "logs"
    if logs_dir.is_dir():
        for p in sorted(logs_dir.iterdir()):
            if p.is_file():
                files.append(f"logs/{p.name}")
    return files


@router.get("/runs")
def list_simio_runs(
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """列出本地 ``simio_exchange`` 暂存目录中的所有交换批次及输出就绪状态。"""
    store = _get_store(cfg)
    root = store.exchange_root
    if not root.is_dir():
        return {"runs": []}

    items: list[tuple[float, dict[str, Any]]] = []
    for rdir in root.iterdir():
        if not rdir.is_dir():
            continue
        manifest_fp = rdir / "manifest.json"
        if not manifest_fp.is_file():
            continue
        try:
            manifest = json.loads(manifest_fp.read_text(encoding="utf-8"))
        except Exception:
            continue

        run_id = str(manifest.get("run_id") or rdir.name)
        out_dir = rdir / "out"
        has_outputs = any(
            (out_dir / f"{tbl}.{ext}").is_file()
            for tbl in ("ManufacturingOrdersOutput", "Routings", "ManufacturingOrders")
            for ext in ("csv", "json")
        )
        input_tables = dict(manifest.get("input_tables") or {})
        if "ChangeoverMatrix" not in input_tables and "changeover_matrix_size" in manifest:
            input_tables["ChangeoverMatrix"] = int(manifest.get("changeover_matrix_size") or 0)
        mtime = rdir.stat().st_mtime
        items.append(
            (
                mtime,
                {
                    "run_id": run_id,
                    "case_id": str(manifest.get("case_id", "")),
                    "scenario_id": str(manifest.get("scenario_id", "")),
                    "mode": str(manifest.get("mode", "plan")),
                    "routing_mode": str(manifest.get("routing_mode", "product")),
                    "contract_version": str(manifest.get("contract_version", "1.0")),
                    "table_row_counts": input_tables,
                    "updated_at": datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(),
                    "has_outputs": has_outputs,
                    "output_files": _collect_output_files(out_dir),
                    "table_urls": {
                        name: f"/api/simio/runs/{run_id}/tables/{name}" for name in input_tables
                    },
                },
            )
        )

    items.sort(key=lambda x: x[0], reverse=True)
    return {"runs": [entry for _, entry in items]}


@router.post("/runs/stage")
def stage_simio_run(
    req: StageSimioRunRequest,
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """为 Simio Web API Importer / 文件通道暂存一批 ISA-95 标准输入数据表。"""
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    rid = req.run_id or f"SIMIO_{req.scenario_id}_{uuid.uuid4().hex[:8]}"
    orders_df = _load_or_build_orders(bundle, rid, req.source_run_id, session)

    package = build_isa95_package(
        bundle,
        orders_df,
        {"run_id": rid, "mode": req.mode, "routing_mode": req.routing_mode},
    )
    store = _get_store(cfg)
    manifest = store.stage_package(package, bundle_case_dir=bundle.case_dir, orders=orders_df)
    return {
        "run_id": rid,
        "manifest": manifest,
        "table_urls": {name: f"/api/simio/runs/{rid}/tables/{name}" for name in package.tables},
    }


@router.post("/runs/run-mcp")
def run_simio_mcp(
    req: RunSimioMcpRequest,
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """通过 Simio Desktop Interactive MCP 执行直连闭环排产与 L1 对账（绝不自动保存 .spfx）。"""
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    rid = req.run_id or f"SIMIO_MCP_{req.scenario_id}_{uuid.uuid4().hex[:8]}"
    orders_df = _load_or_build_orders(
        bundle,
        rid,
        req.source_run_id,
        session,
        max_orders=req.max_orders,
    )

    transport = SimioMcpTransport(
        endpoint_url=req.endpoint_url,
        expected_contract_version=req.expected_contract_version,
        expected_model_name=req.expected_model_name,
    )
    adapter = SimioShopfloorAdapter(
        transport=transport,
        default_mode=req.mode,
        default_routing_mode=req.routing_mode,
    )
    try:
        wo_df, cap_df = adapter.run_schedule(
            orders_df,
            {
                "bundle": bundle,
                "run_id": rid,
                "mode": req.mode,
                "routing_mode": req.routing_mode,
            },
        )
    except SimioSafetyGateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SimioContractError as exc:
        raise HTTPException(status_code=422, detail=f"Simio 输出契约校验失败: {exc}") from exc
    except (SimioTransportError, httpx.HTTPError) as exc:
        raise HTTPException(status_code=502, detail=f"Simio MCP 通信失败: {exc}") from exc

    if req.persist:
        save_shopfloor_run_to_db(
            db_url_or_path=cfg.project_db,
            project_id=req.project_id,
            scenario_id=req.scenario_id,
            run_id=rid,
            orders_df=orders_df,
            wo_feedback_df=wo_df,
            capacity_feedback_df=cap_df,
            backend="L2_SIMIO",
            source_dir=req.endpoint_url,
        )

    l1_l2_diff: dict[str, Any] | None = None
    if req.compare_l1:
        l1_wo, l1_cap = PythonShopfloorAdapter().run_schedule(
            orders_df,
            {"bundle": bundle, "run_id": f"{rid}_L1REF", "seed": 42},
        )
        l1_l2_diff = compare_l1_l2_feedback(l1_wo, l1_cap, wo_df, cap_df)

    return {
        "run_id": rid,
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "backend": "L2_SIMIO",
        "mode": req.mode,
        "orders_count": int(len(orders_df)),
        "wo_rows": int(len(wo_df)),
        "capacity_rows": int(len(cap_df)),
        "persisted": req.persist,
        "l1_vs_l2": l1_l2_diff,
    }


@router.get("/runs/{run_id}/manifest")
def get_simio_manifest(
    run_id: str,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    store = _get_store(cfg)
    try:
        return store.get_manifest(run_id)
    except SimioTransportError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/runs/{run_id}/tables/{table_name}")
def pull_simio_table_page(
    run_id: str,
    table_name: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=1000, ge=1, le=5000),
    cfg: AppConfig = Depends(get_app_config),
) -> list[dict[str, Any]]:
    """供 Simio ``Web API Data Importer`` 分页拉取输入表（越界返回空数组以终止分页）。"""
    store = _get_store(cfg)
    try:
        return store.read_table_page(run_id, table_name, offset=offset, limit=limit)
    except SimioTransportError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/runs/{run_id}/outputs/{artifact_name}")
def push_simio_output_artifact(
    run_id: str,
    artifact_name: str,
    payload: Any = Body(...),
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """接收 Simio ``Web API Data Exporter`` 推送的结果表或原生日志 JSON。"""
    store = _get_store(cfg)
    rows: list[dict[str, Any]]
    if isinstance(payload, list):
        rows = [r for r in payload if isinstance(r, dict)]
    elif isinstance(payload, dict):
        extracted: list[dict[str, Any]] | None = None
        for key in ("rows", "items", "data", "records"):
            val = payload.get(key)
            if isinstance(val, list):
                extracted = [r for r in val if isinstance(r, dict)]
                break
        if extracted is None:
            raise HTTPException(status_code=422, detail="payload 必须为对象数组或包含 rows/data 列表")
        rows = extracted
    else:
        raise HTTPException(status_code=422, detail="不支持的 Simio 输出 JSON 结构")

    try:
        saved = store.save_output_artifact(run_id, artifact_name, rows)
    except SimioTransportError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {
        "run_id": run_id,
        "artifact_name": artifact_name,
        "rows_saved": len(rows),
        "path": str(saved),
    }


@router.post("/runs/{run_id}/finalize")
def finalize_simio_run(
    run_id: str,
    req: FinalizeSimioRunRequest | None = None,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """核验已回传的 Simio 输出表与日志，写入 ``project.sqlite`` 并可选执行 L1 交叉比对。"""
    store = _get_store(cfg)
    try:
        manifest = store.get_manifest(run_id)
        orders_df = store.load_staged_orders(run_id)
        raw_res = store.load_raw_result(run_id)
    except SimioTransportError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    case_id = str(manifest["case_id"])
    scenario_id = str(manifest["scenario_id"])
    bundle = load_bundle_from_db(cfg.project_db, case_id, scenario_id)
    package = build_isa95_package(
        bundle,
        orders_df,
        {
            "run_id": run_id,
            "mode": manifest.get("mode", "plan"),
            "routing_mode": manifest.get("routing_mode", "product"),
        },
    )
    try:
        wo_df, cap_df = parse_isa95_outputs(package, raw_res.outputs, raw_res.logs, bundle, orders_df)
    except SimioContractError as exc:
        raise HTTPException(status_code=422, detail=f"Simio 输出契约校验失败: {exc}") from exc

    save_shopfloor_run_to_db(
        db_url_or_path=cfg.project_db,
        project_id=case_id,
        scenario_id=scenario_id,
        run_id=run_id,
        orders_df=orders_df,
        wo_feedback_df=wo_df,
        capacity_feedback_df=cap_df,
        backend="L2_SIMIO",
        source_dir=str(store.get_run_dir(run_id)),
    )

    l1_l2_diff: dict[str, Any] | None = None
    if req is None or req.compare_l1:
        l1_wo, l1_cap = PythonShopfloorAdapter().run_schedule(
            orders_df,
            {"bundle": bundle, "run_id": f"{run_id}_L1REF", "seed": 42},
        )
        l1_l2_diff = compare_l1_l2_feedback(l1_wo, l1_cap, wo_df, cap_df)

    return {
        "run_id": run_id,
        "project_id": case_id,
        "scenario_id": scenario_id,
        "backend": "L2_SIMIO",
        "status": "COMPLETED",
        "wo_rows": int(len(wo_df)),
        "capacity_rows": int(len(cap_df)),
        "l1_vs_l2": l1_l2_diff,
    }
