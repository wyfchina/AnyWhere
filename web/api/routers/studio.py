"""阶段 3 数据工坊 Web 接口（ETL 体检、聚类降维保真度、历史年度基线校准）。"""

from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import yaml
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from engine.calibration import (
    CalibrationConfig,
    calibrate_baseline,
    load_historical_baseline,
    render_calibration_signoff_markdown,
)
from engine.etl import CustomerClusterConfig, ProductClusterConfig, cluster_case_bundle
from engine.scenario_loader import CaseBundle
from engine.storage.repository import load_bundle_from_db, sync_case_to_db
from web.api.config import AppConfig
from web.api.deps import get_app_config, get_job_manager
from web.api.jobs import JobManager

router = APIRouter(prefix="/studio", tags=["studio"])


class EtlCheckRequest(BaseModel):
    project_id: str
    scenario_id: str


class ClusterPreviewRequest(BaseModel):
    project_id: str
    scenario_id: str
    target_skus: int = Field(default=30, ge=2, le=500)
    target_customers: int = Field(default=50, ge=2, le=500)
    geo_mode: Literal["weighted_kmeans", "grid"] = "weighted_kmeans"
    bom_affinity_mode: Literal["none", "signature", "warn_only"] = "warn_only"


class CalibrateRequest(BaseModel):
    project_id: str
    scenario_id: str
    actuals_dir: str
    max_rounds: int = Field(default=2, ge=1, le=3)
    max_evals: int = Field(default=24, ge=4, le=80)
    apply_yaml: bool = False


def _audit_case_bundle(bundle: CaseBundle) -> list[str]:
    """对规范 CaseBundle 执行外键、坐标、库存边界与交期单调性体检。"""
    errs: list[str] = []
    site_ids = set(bundle.sites["site_id"].astype(str).tolist()) if not bundle.sites.empty else set()
    sku_ids = set(bundle.products["sku_id"].astype(str).tolist()) if not bundle.products.empty else set()

    if not bundle.sites.empty:
        bad_lat = bundle.sites[(bundle.sites["latitude"] < -90.0) | (bundle.sites["latitude"] > 90.0)]
        bad_lon = bundle.sites[(bundle.sites["longitude"] < -180.0) | (bundle.sites["longitude"] > 180.0)]
        if not bad_lat.empty or not bad_lon.empty:
            errs.append(f"站点经纬度越界: lat={len(bad_lat)}, lon={len(bad_lon)}")

    if not bundle.inventory_policies.empty:
        bad_ss = bundle.inventory_policies[
            bundle.inventory_policies["target_max_S"] < bundle.inventory_policies["safety_stock_s"]
        ]
        if not bad_ss.empty:
            errs.append(f"库存策略 target_max_S < safety_stock_s: {len(bad_ss)} 条")

    if not bundle.demand_orders.empty:
        orphan_c = set(bundle.demand_orders["customer_id"].astype(str)) - site_ids
        orphan_s = set(bundle.demand_orders["sku_id"].astype(str)) - sku_ids
        if orphan_c:
            errs.append(f"订单孤儿客户外键: {len(orphan_c)} 个")
        if orphan_s:
            errs.append(f"订单孤儿 SKU 外键: {len(orphan_s)} 个")
        non_pos = bundle.demand_orders[pd.to_numeric(bundle.demand_orders["order_qty"], errors="coerce").fillna(0.0) <= 0]
        if not non_pos.empty:
            errs.append(f"非正需求订单行: {len(non_pos)} 条")
    return errs


@router.post("/etl-check")
def run_canonical_health_check(
    req: EtlCheckRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    errors = _audit_case_bundle(bundle)
    table_counts = {
        "sites": int(len(bundle.sites)),
        "products": int(len(bundle.products)),
        "bom": int(len(bundle.bom)),
        "supplier_catalog": int(len(bundle.supplier_catalog)),
        "production_lines": int(len(bundle.production_lines)),
        "changeover_matrix": int(len(bundle.changeover_matrix)),
        "transport_lanes": int(len(bundle.transport_lanes)),
        "inventory_policies": int(len(bundle.inventory_policies)),
        "sourcing_rules": int(len(bundle.sourcing_rules)),
        "demand_orders": int(len(bundle.demand_orders)),
        "events": int(len(bundle.events)),
    }
    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "errors": errors,
        "table_counts": table_counts,
    }


@router.post("/cluster-preview")
def run_cluster_preview(
    req: ClusterPreviewRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    p_cfg = ProductClusterConfig(target_clusters=req.target_skus, bom_affinity_mode=req.bom_affinity_mode)
    c_cfg = CustomerClusterConfig(target_clusters=req.target_customers, geo_mode=req.geo_mode)
    cres = cluster_case_bundle(bundle, product_cfg=p_cfg, customer_cfg=c_cfg)

    def _clean_df(df: pd.DataFrame) -> list[dict[str, Any]]:
        if df.empty:
            return []
        return json.loads(df.head(20).to_json(orient="records", force_ascii=False))

    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "fidelity": asdict(cres.fidelity),
        "sku_clusters_count": int(cres.fidelity.rep_finished_skus),
        "customer_clusters_count": int(cres.fidelity.rep_customers),
        "sku_map_sample": _clean_df(cres.sku_cluster_map),
        "customer_map_sample": _clean_df(cres.customer_cluster_map),
    }


def _submit_calibration_job(
    cfg: AppConfig,
    jm: JobManager,
    project_id: str,
    scenario_id: str,
    actuals_path: Path,
    max_rounds: int,
    max_evals: int,
    apply_yaml: bool,
) -> dict[str, Any]:
    try:
        load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    def _task(progress: Any) -> dict[str, Any]:
        progress(10.0, "加载历史真实年度基线与案例数据包")
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
        historical = load_historical_baseline(actuals_path, default_currency=bundle.manifest.currency)
        calib_cfg = CalibrationConfig(max_rounds=max_rounds, max_evals=max_evals)
        progress(35.0, "执行多维灵敏度扫描与坐标精调")
        res = calibrate_baseline(bundle, historical, config=calib_cfg)

        overlay_path: str | None = None
        if apply_yaml and bundle.case_dir.is_dir():
            out_y = bundle.case_dir / "scenarios" / "calibrated_baseline.yaml"
            out_y.parent.mkdir(parents=True, exist_ok=True)
            out_y.write_text(
                yaml.safe_dump(res.calibrated_overlay, sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )
            overlay_path = str(out_y)
            sync_case_to_db(bundle.case_dir, cfg.project_db, scenario_names=["calibrated_baseline"])

        return {
            **res.to_signoff_dict(),
            "signoff_markdown": render_calibration_signoff_markdown(res),
            "applied_yaml_path": overlay_path,
        }

    return jm.submit_job("calibration", project_id, scenario_id, _task, initial_message="基线校准任务已提交")


@router.post("/calibrate")
def trigger_calibration(
    req: CalibrateRequest,
    cfg: AppConfig = Depends(get_app_config),
    jm: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    actuals_path = Path(req.actuals_dir)
    if not actuals_path.is_dir():
        raise HTTPException(status_code=400, detail=f"历史真值目录不存在: {actuals_path}")
    return _submit_calibration_job(
        cfg=cfg,
        jm=jm,
        project_id=req.project_id,
        scenario_id=req.scenario_id,
        actuals_path=actuals_path,
        max_rounds=req.max_rounds,
        max_evals=req.max_evals,
        apply_yaml=req.apply_yaml,
    )


@router.post("/calibrate-upload")
async def trigger_calibration_upload(
    project_id: str = Form(...),
    scenario_id: str = Form(...),
    max_rounds: int = Form(default=2, ge=1, le=3),
    max_evals: int = Form(default=24, ge=4, le=80),
    apply_yaml: bool = Form(default=False),
    period_actuals: UploadFile = File(...),
    cost_actuals: UploadFile | None = File(default=None),
    cfg: AppConfig = Depends(get_app_config),
    jm: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    stage_dir = cfg.exports_dir / "calib_uploads" / f"{project_id}_{uuid.uuid4().hex[:8]}"
    stage_dir.mkdir(parents=True, exist_ok=True)
    with (stage_dir / "period_actuals.csv").open("wb") as f:
        shutil.copyfileobj(period_actuals.file, f)

    if cost_actuals is not None and cost_actuals.filename:
        ext = Path(cost_actuals.filename).suffix.lower()
        target_name = f"cost_actuals{ext}" if ext in (".json", ".yaml", ".yml", ".csv") else "cost_actuals.json"
        with (stage_dir / target_name).open("wb") as f:
            shutil.copyfileobj(cost_actuals.file, f)

    return _submit_calibration_job(
        cfg=cfg,
        jm=jm,
        project_id=project_id,
        scenario_id=scenario_id,
        actuals_path=stage_dir,
        max_rounds=max_rounds,
        max_evals=max_evals,
        apply_yaml=apply_yaml,
    )
