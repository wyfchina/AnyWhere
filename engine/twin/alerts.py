"""阶段 6 分级预警规则引擎与跨期生命周期状态追踪（零案例硬编码）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from engine.adapters._calendar import extract_closed_intervals_by_object, resolve_tz, to_aware_dt
from engine.twin.snapshot import RollingForecastResult

AlertType = Literal[
    "SAFETY_STOCK_BREACH",
    "CUSTOMER_OTIF_RISK",
    "LINE_OVERLOAD",
    "DOCK_QUEUE_OVERFLOW",
    "SUPPLY_DISRUPTION_WINDOW",
]
AlertSeverity = Literal["INFO", "WARNING", "CRITICAL"]
AlertLifecycle = Literal["NEW", "PERSISTING", "ESCALATED", "RESOLVED"]

_SEVERITY_RANK: dict[str, int] = {"INFO": 1, "WARNING": 2, "CRITICAL": 3}


class AlertThresholds(BaseModel):
    """可配置数字孪生预警红黄线与财务影响参数。"""

    safety_stock_breach_warn_ratio: float = Field(default=1.0, gt=0.0)
    safety_stock_breach_crit_ratio: float = Field(default=0.5, ge=0.0)
    otif_warn_floor: float = Field(default=0.95, ge=0.0, le=1.0)
    otif_crit_floor: float = Field(default=0.90, ge=0.0, le=1.0)
    key_customer_ids: list[str] = Field(default_factory=list)
    key_customer_otif_floor: float = Field(default=0.96, ge=0.0, le=1.0)
    line_utilization_warn: float = Field(default=0.85, gt=0.0, le=2.0)
    line_utilization_crit: float = Field(default=0.93, gt=0.0, le=2.0)
    effective_cap_warn_floor: float = Field(default=0.90, gt=0.0, le=1.0)
    dock_wait_warn_minutes: float = Field(default=25.0, ge=0.0)
    dock_wait_crit_minutes: float = Field(default=55.0, ge=0.0)
    stockout_orders_warn: int = Field(default=1, ge=1)
    stockout_orders_crit: int = Field(default=3, ge=1)
    default_unit_margin_cny: float = Field(default=80.0, ge=0.0)
    dock_delay_cost_per_hour_cny: float = Field(default=150.0, ge=0.0)


class TwinAlert(BaseModel):
    """单条标准化预警记录（含跨期对比指纹与财务影响估算）。"""

    alert_id: str
    fingerprint: str
    snapshot_id: str
    as_of: str
    alert_type: AlertType
    severity: AlertSeverity
    lifecycle_status: AlertLifecycle = "NEW"
    entity_type: str
    entity_id: str
    sku_id: str | None = None
    period_id: str | None = None
    metric_name: str
    observed_value: float
    threshold_value: float
    estimated_financial_impact_cny: float = Field(ge=0.0)
    recommended_actions: list[str] = Field(default_factory=list)
    summary_zh: str


@dataclass
class AlertEvaluationReport:
    """单期预警评估结果与跨期生命周期汇总。"""

    snapshot_id: str
    as_of: str
    active_alerts: list[TwinAlert] = field(default_factory=list)
    resolved_alerts: list[TwinAlert] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)


def _apply_lifecycle(
    current: list[TwinAlert],
    previous_alerts: list[TwinAlert] | None,
) -> tuple[list[TwinAlert], list[TwinAlert]]:
    prev_by_fp: dict[str, TwinAlert] = {
        a.fingerprint: a for a in (previous_alerts or []) if a.lifecycle_status != "RESOLVED"
    }
    cur_fps: set[str] = set()
    updated_active: list[TwinAlert] = []
    for a in current:
        cur_fps.add(a.fingerprint)
        prev = prev_by_fp.get(a.fingerprint)
        if prev is None:
            lifecycle: AlertLifecycle = "NEW"
        elif _SEVERITY_RANK[a.severity] > _SEVERITY_RANK[prev.severity]:
            lifecycle = "ESCALATED"
        else:
            lifecycle = "PERSISTING"
        updated_active.append(a.model_copy(update={"lifecycle_status": lifecycle}))

    resolved: list[TwinAlert] = []
    for fp, prev in prev_by_fp.items():
        if fp not in cur_fps:
            resolved.append(
                prev.model_copy(
                    update={
                        "lifecycle_status": "RESOLVED",
                        "summary_zh": f"[已消除] {prev.summary_zh}",
                    }
                )
            )
    updated_active.sort(
        key=lambda x: (-_SEVERITY_RANK[x.severity], -x.estimated_financial_impact_cny, x.alert_id)
    )
    return updated_active, resolved


def evaluate_alerts(
    forecast: RollingForecastResult,
    thresholds: AlertThresholds | None = None,
    previous_alerts: list[TwinAlert] | None = None,
) -> AlertEvaluationReport:
    """基于滚动推演结果检查 5 类风险红线，估算财务影响并更新跨期预警状态。"""
    cfg = thresholds or AlertThresholds()
    bundle = forecast.rolling_bundle
    fast = forecast.fast_result
    sid = forecast.snapshot_id
    as_of = forecast.as_of

    sku_value = {
        str(r["sku_id"]): float(r["unit_value"]) if r.get("unit_value") is not None else cfg.default_unit_margin_cny
        for _, r in bundle.products.iterrows()
    }
    avg_line_rate = (
        float(bundle.production_lines["rate_units_per_hour"].mean())
        if not bundle.production_lines.empty
        else 50.0
    )

    alerts: list[TwinAlert] = []
    seq = 0

    def _next_id() -> str:
        nonlocal seq
        seq += 1
        return f"ALT_{sid}_{seq:03d}"

    # 1. 安全库存击穿
    proj_inv = forecast.projected_inventory_df
    if not proj_inv.empty:
        for _, r in proj_inv.iterrows():
            ss = float(r["safety_stock_s"])
            if ss <= 0:
                continue
            cov = float(r["ss_coverage_ratio"])
            if cov < cfg.safety_stock_breach_warn_ratio:
                site_id = str(r["site_id"])
                sku = str(r["sku_id"])
                gap_qty = max(0.0, ss - float(r["projected_ending_qty"]))
                sev: AlertSeverity = "CRITICAL" if cov <= cfg.safety_stock_breach_crit_ratio else "WARNING"
                pen = float(r.get("stockout_penalty_cny_per_unit") or 0.0)
                unit_loss = max(pen, cfg.default_unit_margin_cny * 0.5)
                impact = round(gap_qty * unit_loss, 2)
                alerts.append(
                    TwinAlert(
                        alert_id=_next_id(),
                        fingerprint=f"SAFETY_STOCK_BREACH:{site_id}:{sku}",
                        snapshot_id=sid,
                        as_of=as_of,
                        alert_type="SAFETY_STOCK_BREACH",
                        severity=sev,
                        entity_type=str(r.get("site_type") or "FACILITY"),
                        entity_id=site_id,
                        sku_id=sku,
                        metric_name="ss_coverage_ratio",
                        observed_value=round(cov, 4),
                        threshold_value=cfg.safety_stock_breach_warn_ratio,
                        estimated_financial_impact_cny=impact,
                        recommended_actions=["DC_REBALANCE", "EXPEDITED_TRANSPORT", "BACKUP_SUPPLIER"],
                        summary_zh=f"站点 {site_id} 物料 {sku} 预计期末库存覆盖率 {cov:.1%} 低于安全线，缺口 {gap_qty:.1f} 件",
                    )
                )

    # 2. 全局及重点客户 OTIF 低于红线
    lm = fast.lastmile_schedule_df
    global_otif = float(fast.summary.get("otif_ratio", 1.0))
    if global_otif < cfg.otif_warn_floor:
        sev = "CRITICAL" if global_otif < cfg.otif_crit_floor else "WARNING"
        late_cnt = int((lm["late_minutes"] > 0.0).sum()) if not lm.empty else 1
        avg_order_qty = float(fast.orders_trace_df["order_qty"].mean()) if not fast.orders_trace_df.empty else 50.0
        impact = round(late_cnt * avg_order_qty * cfg.default_unit_margin_cny * 0.35, 2)
        alerts.append(
            TwinAlert(
                alert_id=_next_id(),
                fingerprint="CUSTOMER_OTIF_RISK:NETWORK:*",
                snapshot_id=sid,
                as_of=as_of,
                alert_type="CUSTOMER_OTIF_RISK",
                severity=sev,
                entity_type="NETWORK",
                entity_id="NETWORK",
                metric_name="otif_ratio",
                observed_value=round(global_otif, 4),
                threshold_value=cfg.otif_warn_floor,
                estimated_financial_impact_cny=impact,
                recommended_actions=["EXPEDITED_TRANSPORT", "DC_REBALANCE", "OVERTIME_SHIFT"],
                summary_zh=f"全网滚动 OTIF 预计降至 {global_otif:.1%}（红线 {cfg.otif_warn_floor:.1%}），延误 {late_cnt} 单",
            )
        )

    if not lm.empty and cfg.key_customer_ids:
        for cid in cfg.key_customer_ids:
            sub = lm[lm["customer_id"].astype(str) == cid]
            if sub.empty:
                continue
            cust_otif = float((sub["late_minutes"] <= 0.0).sum()) / len(sub)
            if cust_otif < cfg.key_customer_otif_floor:
                late_cnt = int((sub["late_minutes"] > 0.0).sum())
                impact = round(late_cnt * 50.0 * cfg.default_unit_margin_cny * 0.5, 2)
                alerts.append(
                    TwinAlert(
                        alert_id=_next_id(),
                        fingerprint=f"CUSTOMER_OTIF_RISK:{cid}:*",
                        snapshot_id=sid,
                        as_of=as_of,
                        alert_type="CUSTOMER_OTIF_RISK",
                        severity="CRITICAL" if cust_otif < cfg.otif_crit_floor else "WARNING",
                        entity_type="CUSTOMER",
                        entity_id=cid,
                        metric_name="customer_otif_ratio",
                        observed_value=round(cust_otif, 4),
                        threshold_value=cfg.key_customer_otif_floor,
                        estimated_financial_impact_cny=impact,
                        recommended_actions=["EXPEDITED_TRANSPORT", "DC_REBALANCE"],
                        summary_zh=f"重点客户 {cid} OTIF 降至 {cust_otif:.1%}，存在 {late_cnt} 笔延误风险",
                    )
                )

    # 3. 产线负荷超限 / 有效产能折减过深
    ll = forecast.line_load_df
    if not ll.empty:
        for lid, grp in ll.groupby("line_id"):
            max_util_row = grp.sort_values("utilization_proxy", ascending=False).iloc[0]
            min_eff_row = grp.sort_values("effective_cap_ratio", ascending=True).iloc[0]
            max_util = float(max_util_row["utilization_proxy"])
            min_eff = float(min_eff_row["effective_cap_ratio"])
            if max_util >= cfg.line_utilization_warn or min_eff < cfg.effective_cap_warn_floor:
                fid = str(max_util_row["factory_id"])
                pid = str(max_util_row["period_id"] if max_util >= cfg.line_utilization_warn else min_eff_row["period_id"])
                over_crit = max_util >= cfg.line_utilization_crit or min_eff < (cfg.effective_cap_warn_floor - 0.12)
                sev = "CRITICAL" if over_crit else "WARNING"
                lost_h = float(min_eff_row["changeover_loss_hours"]) + float(min_eff_row["downtime_loss_hours"])
                excess_h = max(0.0, max_util - 1.0) * float(max_util_row["nominal_cap_hours"])
                impact = round(max(1.0, lost_h + excess_h) * avg_line_rate * cfg.default_unit_margin_cny * 0.2, 2)
                obs = max_util if max_util >= cfg.line_utilization_warn else min_eff
                thr = cfg.line_utilization_warn if max_util >= cfg.line_utilization_warn else cfg.effective_cap_warn_floor
                mname = "utilization_proxy" if max_util >= cfg.line_utilization_warn else "effective_cap_ratio"
                alerts.append(
                    TwinAlert(
                        alert_id=_next_id(),
                        fingerprint=f"LINE_OVERLOAD:{lid}:*",
                        snapshot_id=sid,
                        as_of=as_of,
                        alert_type="LINE_OVERLOAD",
                        severity=sev,
                        entity_type="PRODUCTION_LINE",
                        entity_id=str(lid),
                        period_id=pid,
                        metric_name=mname,
                        observed_value=round(obs, 4),
                        threshold_value=thr,
                        estimated_financial_impact_cny=impact,
                        recommended_actions=["OVERTIME_SHIFT", "CROSS_PLANT_TRANSFER", "EXPEDITED_TRANSPORT"],
                        summary_zh=f"产线 {lid}（{fid}/{pid}）负荷率 {max_util:.1%} / 有效产能比 {min_eff:.1%} 触发负荷预警",
                    )
                )

    # 4. DC 月台排队超时
    if not lm.empty:
        for dc_id, grp in lm.groupby("dc_site_id"):
            max_wait = float(grp["gate_wait_minutes"].max())
            avg_wait = float(grp["gate_wait_minutes"].mean())
            if max_wait >= cfg.dock_wait_warn_minutes or avg_wait >= cfg.dock_wait_warn_minutes:
                sev = "CRITICAL" if max_wait >= cfg.dock_wait_crit_minutes else "WARNING"
                tot_wait_h = float(grp["gate_wait_minutes"].sum()) / 60.0
                impact = round(tot_wait_h * cfg.dock_delay_cost_per_hour_cny, 2)
                alerts.append(
                    TwinAlert(
                        alert_id=_next_id(),
                        fingerprint=f"DOCK_QUEUE_OVERFLOW:{dc_id}:*",
                        snapshot_id=sid,
                        as_of=as_of,
                        alert_type="DOCK_QUEUE_OVERFLOW",
                        severity=sev,
                        entity_type="DC",
                        entity_id=str(dc_id),
                        metric_name="max_gate_wait_minutes",
                        observed_value=round(max_wait, 2),
                        threshold_value=cfg.dock_wait_warn_minutes,
                        estimated_financial_impact_cny=impact,
                        recommended_actions=["EXPEDITED_TRANSPORT", "DC_REBALANCE"],
                        summary_zh=f"站点 {dc_id} 月台排队峰值达 {max_wait:.1f} 分钟（均值 {avg_wait:.1f} 分钟）",
                    )
                )

    # 5. 预计断供窗口（风险事件窗口 + 实际厂际缺货订单）
    tz = resolve_tz(bundle.manifest.timezone)
    h_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    h_end = to_aware_dt(forecast.snapshot_meta.get("horizon_end") or (h_start.isoformat()), tz)
    closed_map = extract_closed_intervals_by_object(bundle.events, h_start, tz)
    stockout_cnt = int(fast.summary.get("stockout_orders_count", 0))
    avg_sku_val = sum(sku_value.values()) / max(1, len(sku_value))

    emitted_disruption_obj: set[str] = set()
    for obj_id, intervals in closed_map.items():
        down_h = 0.0
        for b_s, b_e in intervals:
            ov_s, ov_e = max(h_start, b_s), min(h_end, b_e)
            if ov_e > ov_s:
                down_h += (ov_e - ov_s).total_seconds() / 3600.0
        if down_h > 0.0:
            emitted_disruption_obj.add(obj_id)
            sev = "CRITICAL" if (down_h >= 48.0 or stockout_cnt >= cfg.stockout_orders_crit) else "WARNING"
            impact = round(max(1, stockout_cnt) * avg_sku_val * 60.0 + down_h * 120.0, 2)
            alerts.append(
                TwinAlert(
                    alert_id=_next_id(),
                    fingerprint=f"SUPPLY_DISRUPTION_WINDOW:{obj_id}:*",
                    snapshot_id=sid,
                    as_of=as_of,
                    alert_type="SUPPLY_DISRUPTION_WINDOW",
                    severity=sev,
                    entity_type="SITE",
                    entity_id=obj_id,
                    metric_name="disruption_hours",
                    observed_value=round(down_h, 2),
                    threshold_value=0.0,
                    estimated_financial_impact_cny=impact,
                    recommended_actions=["BACKUP_SUPPLIER", "DC_REBALANCE", "EXPEDITED_TRANSPORT", "CROSS_PLANT_TRANSFER"],
                    summary_zh=f"节点 {obj_id} 在未来滚动窗口存在 {down_h:.1f} 小时停供/关闭风险窗口",
                )
            )

    if stockout_cnt >= cfg.stockout_orders_warn and not emitted_disruption_obj:
        sev = "CRITICAL" if stockout_cnt >= cfg.stockout_orders_crit else "WARNING"
        impact = round(stockout_cnt * avg_sku_val * 50.0, 2)
        alerts.append(
            TwinAlert(
                alert_id=_next_id(),
                fingerprint="SUPPLY_DISRUPTION_WINDOW:NETWORK:*",
                snapshot_id=sid,
                as_of=as_of,
                alert_type="SUPPLY_DISRUPTION_WINDOW",
                severity=sev,
                entity_type="NETWORK",
                entity_id="NETWORK",
                metric_name="stockout_orders_count",
                observed_value=float(stockout_cnt),
                threshold_value=float(cfg.stockout_orders_warn),
                estimated_financial_impact_cny=impact,
                recommended_actions=["BACKUP_SUPPLIER", "DC_REBALANCE", "OVERTIME_SHIFT", "EXPEDITED_TRANSPORT"],
                summary_zh=f"未来滚动窗口预计出现 {stockout_cnt} 笔厂际缺货/断供订单",
            )
        )

    active, resolved = _apply_lifecycle(alerts, previous_alerts)
    by_sev: dict[str, int] = {"CRITICAL": 0, "WARNING": 0, "INFO": 0}
    by_type: dict[str, int] = {}
    by_life: dict[str, int] = {"NEW": 0, "PERSISTING": 0, "ESCALATED": 0}
    for a in active:
        by_sev[a.severity] = by_sev.get(a.severity, 0) + 1
        by_type[a.alert_type] = by_type.get(a.alert_type, 0) + 1
        by_life[a.lifecycle_status] = by_life.get(a.lifecycle_status, 0) + 1

    summary = {
        "snapshot_id": sid,
        "as_of": as_of,
        "active_count": len(active),
        "resolved_count": len(resolved),
        "critical_count": by_sev["CRITICAL"],
        "warning_count": by_sev["WARNING"],
        "by_type": by_type,
        "by_lifecycle": {**by_life, "RESOLVED": len(resolved)},
        "total_estimated_financial_impact_cny": round(
            sum(a.estimated_financial_impact_cny for a in active), 2
        ),
    }
    return AlertEvaluationReport(
        snapshot_id=sid,
        as_of=as_of,
        active_alerts=active,
        resolved_alerts=resolved,
        summary=summary,
    )
