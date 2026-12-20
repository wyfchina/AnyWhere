"""分权式 AI 异常诊断、规则合规、对抗式前提证伪与非否决签批门控路由。"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from engine.ai_governance import (
    GateSignOffRequest,
    GovernanceThresholds,
    run_governance_review,
    validate_and_build_signoff,
)
from engine.storage.models import OrderTraceRow, SimulationRunRow
from engine.storage.repository import (
    get_governance_review_from_db,
    get_locally_edited_tables,
    list_governance_reviews_from_db,
    load_bundle_from_db,
    save_governance_review_to_db,
    save_governance_signoff_to_db,
)
from web.api.config import AppConfig
from web.api.deps import get_app_config, get_db_session

router = APIRouter(prefix="/governance", tags=["governance"])


class GovernanceReviewRequest(BaseModel):
    project_id: str
    scenario_id: str
    run_id: str
    benchmark_run_id: str | None = None
    thresholds: GovernanceThresholds = Field(default_factory=GovernanceThresholds)


@router.post("/review")
def create_governance_review(
    req: GovernanceReviewRequest,
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """发起四角色隔离审查：异常诊断、规则合规、前提证伪与知识拓展，并写入门控台账。"""
    run_row = session.get(SimulationRunRow, req.run_id)
    if run_row is None:
        raise HTTPException(status_code=404, detail=f"未找到目标仿真运行记录: {req.run_id}")

    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    run_summary = json.loads(run_row.summary_json or "{}")
    run_meta = {
        "backend": run_row.backend,
        "native_currency": run_summary.get(
            "native_currency", "CNY" if run_row.backend.startswith("L1") else "USD"
        ),
    }

    baseline_summary: dict[str, Any] | None = None
    baseline_meta: dict[str, Any] | None = None
    if req.benchmark_run_id and req.benchmark_run_id != req.run_id:
        bench_row = session.get(SimulationRunRow, req.benchmark_run_id)
        if bench_row is not None:
            baseline_summary = json.loads(bench_row.summary_json or "{}")
            baseline_meta = {
                "backend": bench_row.backend,
                "native_currency": baseline_summary.get(
                    "native_currency", "CNY" if bench_row.backend.startswith("L1") else "USD"
                ),
            }

    # 查询四段式订单溯源根因分布
    trace_rows = session.execute(
        select(OrderTraceRow.root_cause_tag, func.count(OrderTraceRow.id))
        .where(OrderTraceRow.run_id == req.run_id)
        .group_by(OrderTraceRow.root_cause_tag)
    ).all()
    trace_stats = {str(tag): int(cnt) for tag, cnt in trace_rows}

    edited_tables = get_locally_edited_tables(cfg.project_db, req.project_id, req.scenario_id)

    packet = run_governance_review(
        bundle=bundle,
        project_id=req.project_id,
        run_id=req.run_id,
        run_summary=run_summary,
        run_meta=run_meta,
        baseline_summary=baseline_summary,
        baseline_meta=baseline_meta,
        trace_stats=trace_stats,
        edited_tables=edited_tables,
        benchmark_run_id=req.benchmark_run_id,
        thresholds=req.thresholds,
    )
    pkt_dict = packet.model_dump()
    save_governance_review_to_db(cfg.project_db, pkt_dict)
    return pkt_dict


@router.get("/reviews")
def list_governance_reviews(
    project_id: str | None = None,
    run_id: str | None = None,
    limit: int = 30,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """查询历史治理审查与门控放行记录列表。"""
    items = list_governance_reviews_from_db(
        cfg.project_db, project_id=project_id, run_id=run_id, limit=limit
    )
    return {"reviews": items}


@router.get("/reviews/{review_id}")
def get_governance_review(
    review_id: str,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """获取单次四分权治理审查完整细节与人工签批历史。"""
    try:
        return get_governance_review_from_db(cfg.project_db, review_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/reviews/{review_id}/signoff")
def signoff_governance_review(
    review_id: str,
    req: GateSignOffRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """提交决策人对强制质询的逐项回应与签批决定（系统仅行质询权，不行硬否决权）。"""
    try:
        pkt = get_governance_review_from_db(cfg.project_db, review_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    try:
        record, new_status, new_label = validate_and_build_signoff(pkt, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    updated_pkt = save_governance_signoff_to_db(
        cfg.project_db,
        review_id=review_id,
        signoff_record=record.model_dump(),
        new_gate_status=new_status,
        new_gate_label=new_label,
    )
    return {"signoff": record.model_dump(), "review": updated_pkt}
