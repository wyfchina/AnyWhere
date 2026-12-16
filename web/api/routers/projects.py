"""工程项目、场景谱系（Base + Overlay）与主数据表路由。"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import pandas as pd
import yaml
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.scenario_loader import ScenarioOverlay
from engine.storage.models import ProjectRow, ScenarioRow, SimulationRunRow, SiteRow
from engine.storage.repository import load_bundle_from_db, sync_case_to_db
from web.api.bootstrap import sync_workspace_to_db
from web.api.config import AppConfig
from web.api.deps import get_app_config, get_db_session

router = APIRouter(prefix="/projects", tags=["projects"])

_VALID_TABLES = {
    "sites",
    "products",
    "bom",
    "supplier_catalog",
    "production_lines",
    "changeover_matrix",
    "transport_lanes",
    "inventory_policies",
    "sourcing_rules",
    "demand_orders",
    "facility_expenses",
    "events",
    "fleets",
}


class DeriveScenarioRequest(BaseModel):
    scenario_id: str = Field(min_length=1, max_length=120)
    description: str = ""
    parent_scenario_id: str | None = None
    period_demand_multipliers: dict[str, float] = Field(default_factory=dict)
    inventory_multipliers: list[dict[str, Any]] = Field(default_factory=list)
    changeover_time_multiplier: float = Field(default=1.0, gt=0.0)
    events: list[dict[str, Any]] = Field(default_factory=list)
    path_co2_per_unit: dict[str, float] = Field(default_factory=dict)


def _clean_record(rec: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in rec.items():
        if v is None:
            out[k] = None
        elif isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            out[k] = None
        elif isinstance(v, pd.Timestamp):
            out[k] = None if pd.isna(v) else v.isoformat()
        elif hasattr(v, "item"):
            out[k] = v.item()
        else:
            out[k] = v
    return out


@router.get("")
def list_projects(session: Session = Depends(get_db_session)) -> dict[str, Any]:
    projs = session.scalars(select(ProjectRow).order_by(ProjectRow.project_id)).all()
    out: list[dict[str, Any]] = []
    for p in projs:
        scens = session.scalars(select(ScenarioRow).where(ScenarioRow.project_id == p.project_id)).all()
        runs = session.scalars(select(SimulationRunRow).where(SimulationRunRow.project_id == p.project_id)).all()
        site_cnt = 0
        if scens:
            site_cnt = len(
                session.scalars(select(SiteRow.id).where(SiteRow.scenario_pk == scens[0].id)).all()
            )
        out.append(
            {
                "project_id": p.project_id,
                "description": p.description,
                "case_dir": p.case_dir,
                "horizon_start": p.horizon_start.isoformat() if p.horizon_start else None,
                "horizon_weeks": p.horizon_weeks,
                "timezone": p.timezone,
                "currency": p.currency,
                "alx_export_currency": p.alx_export_currency,
                "cny_per_usd": p.cny_per_usd,
                "scenario_count": len(scens),
                "run_count": len(runs),
                "site_count": site_cnt,
            }
        )
    return {"projects": out}


@router.post("/sync")
def sync_projects(cfg: AppConfig = Depends(get_app_config)) -> dict[str, Any]:
    return sync_workspace_to_db(cfg)


@router.get("/{project_id}/scenarios")
def list_project_scenarios(
    project_id: str,
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    proj = session.get(ProjectRow, project_id)
    if proj is None:
        raise HTTPException(status_code=404, detail=f"未找到工程: {project_id}")

    scens = session.scalars(
        select(ScenarioRow).where(ScenarioRow.project_id == project_id).order_by(ScenarioRow.id)
    ).all()
    runs = session.scalars(
        select(SimulationRunRow)
        .where(SimulationRunRow.project_id == project_id)
        .order_by(SimulationRunRow.created_at.desc())
    ).all()

    runs_by_scen: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        sjson = json.loads(r.summary_json or "{}")
        runs_by_scen.setdefault(r.scenario_id, []).append(
            {
                "run_id": r.run_id,
                "backend": r.backend,
                "scope": sjson.get("scope", "coupled"),
                "native_currency": sjson.get("native_currency", "CNY" if r.backend.startswith("L1") else "USD"),
                "status": r.status,
                "converged": r.converged,
                "capabilities": sjson.get("capabilities", []),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )

    items: list[dict[str, Any]] = []
    for sc in scens:
        items.append(
            {
                "scenario_id": sc.scenario_id,
                "scenario_name": sc.scenario_name,
                "description": sc.description,
                "parent_scenario_id": sc.parent_scenario_id,
                "period_demand_multipliers": json.loads(sc.period_demand_multipliers_json or "{}"),
                "path_co2_per_unit": json.loads(sc.path_co2_per_unit_json or "{}"),
                "runs": runs_by_scen.get(sc.scenario_id, []),
            }
        )
    return {"project_id": project_id, "scenarios": items}


@router.post("/{project_id}/scenarios/derive")
def derive_scenario(
    project_id: str,
    req: DeriveScenarioRequest,
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    proj = session.get(ProjectRow, project_id)
    if proj is None:
        raise HTTPException(status_code=404, detail=f"未找到工程: {project_id}")

    case_dir = Path(proj.case_dir)
    if not case_dir.is_dir():
        raise HTTPException(status_code=400, detail=f"工程本地目录不可用: {case_dir}")

    overlay = ScenarioOverlay.model_validate(
        {
            "scenario_id": req.scenario_id,
            "description": req.description,
            "period_demand_multipliers": req.period_demand_multipliers,
            "inventory_multipliers": req.inventory_multipliers,
            "changeover_time_multiplier": req.changeover_time_multiplier,
            "events": req.events,
            "path_co2_per_unit": req.path_co2_per_unit,
        }
    )

    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", req.scenario_id).strip("_").lower() or "derived_scenario"
    scen_file = case_dir / "scenarios" / f"{slug}.yaml"
    scen_file.parent.mkdir(parents=True, exist_ok=True)
    payload = overlay.model_dump(mode="json")
    if req.parent_scenario_id:
        payload["parent_scenario_id"] = req.parent_scenario_id
    scen_file.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")

    sync_case_to_db(case_dir, cfg.project_db, scenario_names=[slug])
    if req.parent_scenario_id:
        scen_row = session.scalar(
            select(ScenarioRow).where(
                ScenarioRow.project_id == project_id,
                ScenarioRow.scenario_id == req.scenario_id,
            )
        )
        if scen_row is not None:
            scen_row.parent_scenario_id = req.parent_scenario_id
            session.commit()
    return {
        "project_id": project_id,
        "scenario_id": req.scenario_id,
        "scenario_name": slug,
        "yaml_path": str(scen_file),
    }


@router.get("/{project_id}/scenarios/{scenario_id}/tables/{table_name}")
def get_scenario_table_preview(
    project_id: str,
    scenario_id: str,
    table_name: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    if table_name not in _VALID_TABLES:
        raise HTTPException(status_code=400, detail=f"未知表名: {table_name}")
    try:
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    df: pd.DataFrame = getattr(bundle, table_name)
    total = int(len(df))
    sliced = df.iloc[offset : offset + limit]
    rows = [_clean_record(r) for r in sliced.to_dict("records")]
    return {
        "project_id": project_id,
        "scenario_id": scenario_id,
        "table_name": table_name,
        "columns": list(df.columns),
        "total_rows": total,
        "offset": offset,
        "limit": limit,
        "rows": rows,
    }
