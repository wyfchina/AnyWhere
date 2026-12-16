"""阶段 6 运营级数字孪生 FastAPI 路由（``/api/twin/*``）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from engine.storage.repository import load_bundle_from_db
from engine.twin import (
    AlertThresholds,
    CountermeasureSpec,
    OperationalSnapshot,
    TwinAlert,
    derive_countermeasures_for_alert,
    evaluate_alerts,
    evaluate_countermeasures,
    run_rolling_forecast,
)
from web.api.config import AppConfig
from web.api.deps import get_app_config

router = APIRouter(prefix="/twin", tags=["twin"])


class RollingForecastRequest(BaseModel):
    project_id: str
    scenario_id: str
    snapshot: OperationalSnapshot
    thresholds: AlertThresholds | None = None
    previous_alerts: list[TwinAlert] = Field(default_factory=list)
    max_iters: int = Field(default=2, ge=1, le=6)
    seed: int = 42
    persist: bool = True


class EvaluateCountermeasuresRequest(BaseModel):
    project_id: str
    scenario_id: str
    snapshot: OperationalSnapshot
    thresholds: AlertThresholds | None = None
    alert_type: str | None = None
    alert_index: int = Field(default=0, ge=0)
    custom_specs: list[CountermeasureSpec] = Field(default_factory=list)
    max_iters: int = Field(default=2, ge=1, le=6)
    seed: int = 42


@router.post("/rolling-forecast")
def twin_rolling_forecast(
    req: RollingForecastRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """注入实态快照，执行短周期滚动推演并输出分级预警清单。"""
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    forecast = run_rolling_forecast(
        base_bundle=bundle,
        snapshot=req.snapshot,
        max_iters=req.max_iters,
        seed=req.seed,
        project_db=cfg.project_db if req.persist else None,
    )
    alert_rep = evaluate_alerts(
        forecast=forecast,
        thresholds=req.thresholds,
        previous_alerts=req.previous_alerts,
    )
    return {
        "snapshot_id": forecast.snapshot_id,
        "as_of": forecast.as_of,
        "horizon_weeks": forecast.horizon_weeks,
        "run_id": forecast.run_id,
        "elapsed_seconds": forecast.elapsed_seconds,
        "summary": forecast.fast_result.summary,
        "projected_inventory": forecast.projected_inventory_df.to_dict("records"),
        "line_load": forecast.line_load_df.to_dict("records"),
        "alerts": {
            "summary": alert_rep.summary,
            "active_alerts": [a.model_dump() for a in alert_rep.active_alerts],
            "resolved_alerts": [a.model_dump() for a in alert_rep.resolved_alerts],
        },
    }


@router.post("/countermeasures/evaluate")
def twin_evaluate_countermeasures(
    req: EvaluateCountermeasuresRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """针对指定预警（或默认最高优先级预警）派生应急动作并输出量化权衡矩阵。"""
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    forecast = run_rolling_forecast(
        base_bundle=bundle,
        snapshot=req.snapshot,
        max_iters=req.max_iters,
        seed=req.seed,
        project_db=None,
    )
    alert_rep = evaluate_alerts(forecast=forecast, thresholds=req.thresholds)

    chosen_alert: TwinAlert | None = None
    if alert_rep.active_alerts:
        if req.alert_type:
            matched = [a for a in alert_rep.active_alerts if a.alert_type == req.alert_type]
            chosen_alert = matched[min(req.alert_index, len(matched) - 1)] if matched else alert_rep.active_alerts[0]
        else:
            chosen_alert = alert_rep.active_alerts[min(req.alert_index, len(alert_rep.active_alerts) - 1)]

    specs = list(req.custom_specs)
    if not specs:
        if chosen_alert is not None:
            specs = derive_countermeasures_for_alert(chosen_alert, forecast.rolling_bundle)
        else:
            # 无活动预警时仍基于网络拓扑生成通用备选演练组合
            fallback_alert = TwinAlert(
                alert_id="ALT_SIM_DEFAULT",
                fingerprint="SUPPLY_DISRUPTION_WINDOW:NETWORK:*",
                snapshot_id=forecast.snapshot_id,
                as_of=forecast.as_of,
                alert_type="SUPPLY_DISRUPTION_WINDOW",
                severity="INFO",
                entity_type="NETWORK",
                entity_id="NETWORK",
                metric_name="otif_ratio",
                observed_value=float(forecast.fast_result.summary.get("otif_ratio", 1.0)),
                threshold_value=0.95,
                estimated_financial_impact_cny=0.0,
                summary_zh="常规韧性预案对比推演",
            )
            specs = derive_countermeasures_for_alert(fallback_alert, forecast.rolling_bundle)

    report = evaluate_countermeasures(
        base_forecast=forecast,
        specs=specs,
        alert=chosen_alert,
        thresholds=req.thresholds,
        max_iters=req.max_iters,
        seed=req.seed,
    )
    return {
        "target_alert": chosen_alert.model_dump() if chosen_alert is not None else None,
        "tradeoff_report": report.to_dict(),
    }
