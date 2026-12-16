"""阶段 6 标准化应急对策自动派生与量化权衡引擎（零案例硬编码）。"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field, replace
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field

from engine.adapters.protocols import ShopfloorAdapter
from engine.orchestrator import run_fast_loop
from engine.scenario_loader import CaseBundle
from engine.twin.alerts import AlertThresholds, TwinAlert, evaluate_alerts
from engine.twin.snapshot import RollingForecastResult, _build_projected_inventory_and_line_load

CountermeasureActionType = Literal[
    "OVERTIME_SHIFT",
    "CROSS_PLANT_TRANSFER",
    "EXPEDITED_TRANSPORT",
    "DC_REBALANCE",
    "BACKUP_SUPPLIER",
]


class CountermeasureSpec(BaseModel):
    """单套标准化应急动作规格契约。"""

    action_id: str = Field(min_length=1)
    action_type: CountermeasureActionType
    name: str = Field(min_length=1)
    description: str = ""
    target_site_id: str | None = None
    target_sku_id: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    estimated_action_cost_cny: float = Field(default=0.0, ge=0.0)


class CountermeasureOutcome(BaseModel):
    """单套应急动作推演后的量化权衡结果。"""

    action_id: str
    action_type: CountermeasureActionType
    name: str
    incremental_action_cost_cny: float
    baseline_network_cost_cny: float
    after_network_cost_cny: float
    network_cost_delta_cny: float
    otif_before: float
    otif_after: float
    otif_delta: float
    stockout_orders_before: int
    stockout_orders_after: int
    saved_stockout_orders: int
    recovered_value_cny: float
    net_benefit_cny: float
    roi_ratio: float
    remaining_critical_alerts: int
    remaining_total_alerts: int
    elapsed_seconds: float


@dataclass
class CountermeasureTradeoffReport:
    """应急对策量化比选矩阵报告。"""

    snapshot_id: str
    alert_id: str
    baseline_summary: dict[str, Any]
    outcomes: list[CountermeasureOutcome] = field(default_factory=list)
    recommended_action_id: str | None = None
    total_elapsed_seconds: float = 0.0

    def to_dataframe(self) -> pd.DataFrame:
        if not self.outcomes:
            return pd.DataFrame()
        return pd.DataFrame([o.model_dump() for o in self.outcomes])

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "alert_id": self.alert_id,
            "baseline_summary": self.baseline_summary,
            "recommended_action_id": self.recommended_action_id,
            "total_elapsed_seconds": self.total_elapsed_seconds,
            "outcomes": [o.model_dump() for o in self.outcomes],
        }


def _bump_hhmm(raw: str, add_minutes: int) -> str:
    text = str(raw or "17:00").strip()
    if ":" not in text:
        return "22:00"
    try:
        hh, mm = [int(x) for x in text.split(":")[:2]]
    except ValueError:
        return "22:00"
    tot = min(22 * 60 + 30, hh * 60 + mm + add_minutes)
    return f"{tot // 60:02d}:{tot % 60:02d}"


def derive_countermeasures_for_alert(
    alert: TwinAlert,
    bundle: CaseBundle,
) -> list[CountermeasureSpec]:
    """根据预警类型与网络主数据动态派生 >= 3 套可执行的标准化应急对策。"""
    site_types = {str(r["site_id"]): str(r["site_type"]) for _, r in bundle.sites.iterrows()}
    factory_ids = [sid for sid, st in site_types.items() if st == "FACTORY"]
    dc_ids = [sid for sid, st in site_types.items() if st in ("DC", "CROSS_DOCK")]
    sup_ids = [str(r["supplier_id"]) for _, r in bundle.supplier_catalog.iterrows()]
    line_to_fac = {
        str(r["line_id"]): str(r["factory_id"]) for _, r in bundle.production_lines.iterrows()
    }

    target_factory = (
        alert.entity_id
        if site_types.get(alert.entity_id) == "FACTORY"
        else line_to_fac.get(alert.entity_id, factory_ids[0] if factory_ids else None)
    )
    target_dc = (
        alert.entity_id
        if site_types.get(alert.entity_id) in ("DC", "CROSS_DOCK")
        else (dc_ids[0] if dc_ids else None)
    )
    target_sup = (
        alert.entity_id
        if site_types.get(alert.entity_id) == "SUPPLIER" or alert.entity_id in sup_ids
        else None
    )

    specs: list[CountermeasureSpec] = []
    if alert.alert_type in ("SUPPLY_DISRUPTION_WINDOW", "SAFETY_STOCK_BREACH"):
        specs.append(
            CountermeasureSpec(
                action_id="CM_BACKUP_SUPPLIER",
                action_type="BACKUP_SUPPLIER",
                name="启用备用供应商与替代货源",
                description="屏蔽受阻供应商断供窗口并切换至可用备用货源（含备用采购溢价）",
                target_site_id=target_sup,
                target_sku_id=alert.sku_id,
                params={"backup_premium_pct": 0.12},
            )
        )
        specs.append(
            CountermeasureSpec(
                action_id="CM_DC_REBALANCE",
                action_type="DC_REBALANCE",
                name="DC 间富余库存紧急调拨",
                description="从库存最充裕的 DC 调拨可用成品至缺口 DC",
                target_site_id=target_dc,
                target_sku_id=alert.sku_id,
                params={"transfer_qty": 120.0, "unit_transfer_cost_cny": 12.0},
            )
        )
        specs.append(
            CountermeasureSpec(
                action_id="CM_EXPEDITED_TRANS",
                action_type="EXPEDITED_TRANSPORT",
                name="干线与末端加急直发",
                description="干线/末端在途时效压缩 40% 并后延发运截单时间，增加 1 个月台",
                target_site_id=target_dc,
                params={"transit_factor": 0.6, "cutoff_extend_minutes": 120, "surcharge_pct": 0.25, "add_dock_gate": True},
            )
        )
        specs.append(
            CountermeasureSpec(
                action_id="CM_OVERTIME",
                action_type="OVERTIME_SHIFT",
                name="上游工厂增班加班赶工",
                description="提升可用工厂产线每日有效班次工时以加速补库",
                target_site_id=target_factory,
                params={"extra_daily_hours": 4.0, "hourly_overtime_cost_cny": 350.0},
            )
        )
    elif alert.alert_type == "LINE_OVERLOAD":
        specs.append(
            CountermeasureSpec(
                action_id="CM_OVERTIME",
                action_type="OVERTIME_SHIFT",
                name="产线加班增班（+4h/天）",
                description="扩大目标工厂产线日有效工作时长（封顶 22h）",
                target_site_id=target_factory,
                params={"extra_daily_hours": 4.0, "hourly_overtime_cost_cny": 320.0},
            )
        )
        specs.append(
            CountermeasureSpec(
                action_id="CM_CROSS_PLANT",
                action_type="CROSS_PLANT_TRANSFER",
                name="跨厂产线工艺授权与转产",
                description="将受限产品族授权至其他工厂兼容产线分流",
                target_site_id=target_factory,
                target_sku_id=alert.sku_id,
                params={"setup_mold_cost_cny": 4500.0},
            )
        )
        specs.append(
            CountermeasureSpec(
                action_id="CM_EXPEDITED_TRANS",
                action_type="EXPEDITED_TRANSPORT",
                name="加急干线直发抢交期",
                description="缩短发运在途时长弥补车间排产延后",
                target_site_id=target_dc,
                params={"transit_factor": 0.6, "cutoff_extend_minutes": 90, "surcharge_pct": 0.25, "add_dock_gate": False},
            )
        )
    else:  # CUSTOMER_OTIF_RISK / DOCK_QUEUE_OVERFLOW
        specs.append(
            CountermeasureSpec(
                action_id="CM_EXPEDITED_TRANS",
                action_type="EXPEDITED_TRANSPORT",
                name="末端加急配送与增开月台",
                description="压缩在途时效、后延截单并增开月台以削减排队等待",
                target_site_id=target_dc,
                params={"transit_factor": 0.6, "cutoff_extend_minutes": 120, "surcharge_pct": 0.22, "add_dock_gate": True},
            )
        )
        specs.append(
            CountermeasureSpec(
                action_id="CM_DC_REBALANCE",
                action_type="DC_REBALANCE",
                name="前置 DC 调拨补货",
                description="调拨富余库存至高风险 DC 缩短履约距离",
                target_site_id=target_dc,
                target_sku_id=alert.sku_id,
                params={"transfer_qty": 100.0, "unit_transfer_cost_cny": 10.0},
            )
        )
        specs.append(
            CountermeasureSpec(
                action_id="CM_OVERTIME",
                action_type="OVERTIME_SHIFT",
                name="工厂提前加班赶产",
                description="工厂增班 +3h/天提前交付成品至 DC",
                target_site_id=target_factory,
                params={"extra_daily_hours": 3.0, "hourly_overtime_cost_cny": 320.0},
            )
        )
        specs.append(
            CountermeasureSpec(
                action_id="CM_CROSS_PLANT",
                action_type="CROSS_PLANT_TRANSFER",
                name="跨厂协同转产分流",
                description="开放全网产线工艺族互备分流",
                target_site_id=target_factory,
                params={"setup_mold_cost_cny": 4000.0},
            )
        )
    return specs


def apply_countermeasure_to_bundle(
    bundle: CaseBundle,
    spec: CountermeasureSpec,
) -> tuple[CaseBundle, float]:
    """非侵入地将单个应急动作应用于 ``CaseBundle`` 副本，并返回显式动作追加成本。"""
    new_bundle = replace(
        bundle,
        scenario_id=f"{bundle.scenario_id}__{spec.action_id}",
        sites=bundle.sites.copy(deep=True),
        products=bundle.products.copy(deep=True),
        bom=bundle.bom.copy(deep=True),
        supplier_catalog=bundle.supplier_catalog.copy(deep=True),
        production_lines=bundle.production_lines.copy(deep=True),
        changeover_matrix=bundle.changeover_matrix.copy(deep=True),
        transport_lanes=bundle.transport_lanes.copy(deep=True),
        inventory_policies=bundle.inventory_policies.copy(deep=True),
        sourcing_rules=bundle.sourcing_rules.copy(deep=True),
        demand_orders=bundle.demand_orders.copy(deep=True),
        facility_expenses=bundle.facility_expenses.copy(deep=True),
        events=bundle.events.copy(deep=True),
        period_demand_multipliers=copy.deepcopy(bundle.period_demand_multipliers),
        path_co2_per_unit=copy.deepcopy(bundle.path_co2_per_unit),
        fleets=bundle.fleets.copy(deep=True),
    )

    h_weeks = int(new_bundle.manifest.horizon_weeks)
    inc_cost = float(spec.estimated_action_cost_cny)

    if spec.action_type == "OVERTIME_SHIFT":
        extra_h = max(1.0, float(spec.params.get("extra_daily_hours", 4.0)))
        rate_cny = max(50.0, float(spec.params.get("hourly_overtime_cost_cny", 320.0)))
        lines = new_bundle.production_lines
        mask = (
            lines["factory_id"].astype(str) == spec.target_site_id
            if spec.target_site_id and (lines["factory_id"].astype(str) == spec.target_site_id).any()
            else pd.Series([True] * len(lines), index=lines.index)
        )
        added_total_h = 0.0
        for idx in lines[mask].index:
            cur_h = float(lines.at[idx, "daily_shift_hours"])
            new_h = min(22.0, cur_h + extra_h)
            added_total_h += max(0.0, new_h - cur_h) * 7.0 * h_weeks
            lines.at[idx, "daily_shift_hours"] = round(new_h, 2)
        if inc_cost <= 0.0:
            inc_cost = round(added_total_h * rate_cny, 2)

    elif spec.action_type == "CROSS_PLANT_TRANSFER":
        all_fams = sorted({str(x) for x in new_bundle.products["product_family"].tolist() if str(x) != "RAW_MAT"})
        if spec.target_sku_id:
            sku_rows = new_bundle.products[new_bundle.products["sku_id"].astype(str) == spec.target_sku_id]
            target_fams = [str(sku_rows["product_family"].iloc[0])] if not sku_rows.empty else all_fams
        else:
            target_fams = all_fams
        lines = new_bundle.production_lines
        changed_lines = 0
        for idx in lines.index:
            if spec.target_site_id and str(lines.at[idx, "factory_id"]) == spec.target_site_id:
                continue
            cur = {x.strip() for x in str(lines.at[idx, "supported_families"] or "").split(";") if x.strip()}
            merged = sorted(cur | set(target_fams))
            if merged != sorted(cur):
                lines.at[idx, "supported_families"] = ";".join(merged)
                changed_lines += 1
        if changed_lines == 0:
            for idx in lines.index:
                lines.at[idx, "supported_families"] = ";".join(all_fams)
                changed_lines += 1
        if inc_cost <= 0.0:
            inc_cost = round(float(spec.params.get("setup_mold_cost_cny", 4500.0)) * max(1, min(changed_lines, 2)), 2)

    elif spec.action_type == "EXPEDITED_TRANSPORT":
        t_factor = min(0.95, max(0.3, float(spec.params.get("transit_factor", 0.6))))
        ext_min = int(spec.params.get("cutoff_extend_minutes", 120))
        sur_pct = max(0.05, float(spec.params.get("surcharge_pct", 0.25)))
        lanes = new_bundle.transport_lanes
        mask = (
            (lanes["dest_site_id"].astype(str) == spec.target_site_id)
            | (lanes["origin_site_id"].astype(str) == spec.target_site_id)
            if spec.target_site_id
            and (
                (lanes["dest_site_id"].astype(str) == spec.target_site_id)
                | (lanes["origin_site_id"].astype(str) == spec.target_site_id)
            ).any()
            else pd.Series([True] * len(lanes), index=lanes.index)
        )
        added_freight = 0.0
        for idx in lanes[mask].index:
            lanes.at[idx, "transit_hours"] = round(max(0.5, float(lanes.at[idx, "transit_hours"]) * t_factor), 2)
            lanes.at[idx, "cutoff_time_hhmm"] = _bump_hhmm(str(lanes.at[idx, "cutoff_time_hhmm"]), ext_min)
            old_fix = float(lanes.at[idx, "fixed_trip_cost_cny"])
            lanes.at[idx, "fixed_trip_cost_cny"] = round(old_fix * (1.0 + sur_pct), 2)
            added_freight += max(120.0, old_fix * sur_pct)
        if spec.params.get("add_dock_gate", True):
            s_mask = new_bundle.sites["site_type"].isin(["DC", "CROSS_DOCK"])
            for idx in new_bundle.sites[s_mask].index:
                cur_g = new_bundle.sites.at[idx, "dock_gates_count"]
                if pd.notna(cur_g):
                    new_bundle.sites.at[idx, "dock_gates_count"] = int(cur_g) + 1
        if inc_cost <= 0.0:
            inc_cost = round(added_freight * max(1, h_weeks), 2)

    elif spec.action_type == "DC_REBALANCE":
        dc_ids = [
            str(r["site_id"])
            for _, r in new_bundle.sites.iterrows()
            if str(r["site_type"]) in ("DC", "CROSS_DOCK")
        ]
        inv = new_bundle.inventory_policies
        dc_inv = inv[inv["facility_id"].astype(str).isin(dc_ids)]
        t_qty = float(spec.params.get("transfer_qty", 120.0))
        moved_total = 0.0
        if not dc_inv.empty and len(dc_ids) >= 2:
            target_dc = spec.target_site_id if spec.target_site_id in dc_ids else None
            if target_dc is None:
                by_dc = dc_inv.groupby("facility_id")["initial_on_hand"].sum()
                target_dc = str(by_dc.idxmin())
            other_dcs = [d for d in dc_ids if d != target_dc]
            target_skus = (
                [spec.target_sku_id]
                if spec.target_sku_id
                else sorted({str(x) for x in dc_inv["sku_id"].tolist()})[:3]
            )
            for sku in target_skus:
                src_sub = dc_inv[(dc_inv["facility_id"].isin(other_dcs)) & (dc_inv["sku_id"].astype(str) == sku)]
                if src_sub.empty:
                    continue
                richest_idx = int(src_sub["initial_on_hand"].idxmax())
                avail = float(inv.at[richest_idx, "initial_on_hand"])
                move_q = min(t_qty, round(avail * 0.45, 2))
                if move_q <= 0.0:
                    continue
                inv.at[richest_idx, "initial_on_hand"] = round(avail - move_q, 2)
                dest_sub = inv[(inv["facility_id"].astype(str) == target_dc) & (inv["sku_id"].astype(str) == sku)]
                if not dest_sub.empty:
                    d_idx = int(dest_sub.index[0])
                    inv.at[d_idx, "initial_on_hand"] = round(float(inv.at[d_idx, "initial_on_hand"]) + move_q, 2)
                else:
                    inv_new = {
                        "facility_id": target_dc,
                        "sku_id": sku,
                        "initial_on_hand": move_q,
                        "safety_stock_s": round(move_q * 0.5, 2),
                        "target_max_S": round(move_q * 1.5, 2),
                        "annual_holding_rate": 0.15,
                        "stockout_penalty_cny_per_unit": 100.0,
                    }
                    new_bundle.inventory_policies = pd.concat(
                        [new_bundle.inventory_policies, pd.DataFrame([inv_new])],
                        ignore_index=True,
                    )
                    inv = new_bundle.inventory_policies
                moved_total += move_q
        if inc_cost <= 0.0:
            unit_tr = float(spec.params.get("unit_transfer_cost_cny", 12.0))
            inc_cost = round(max(600.0, moved_total * unit_tr), 2)

    elif spec.action_type == "BACKUP_SUPPLIER":
        prem_pct = max(0.02, float(spec.params.get("backup_premium_pct", 0.12)))
        ev = new_bundle.events
        if not ev.empty:
            sup_objs = {str(x) for x in new_bundle.supplier_catalog["supplier_id"].tolist()}
            if spec.target_site_id and spec.target_site_id in sup_objs:
                ev = ev[ev["target_object"].astype(str) != spec.target_site_id].reset_index(drop=True)
            else:
                ev = ev[~ev["target_object"].astype(str).isin(sup_objs)].reset_index(drop=True)
            new_bundle.events = ev
        cat = new_bundle.supplier_catalog
        if not cat.empty:
            # 将备用供应商价格按溢价激活为主要可用来源
            backup_mask = cat["supply_role"].astype(str).str.upper() != "PRIMARY"
            if backup_mask.any():
                cat.loc[backup_mask, "reliability_pct"] = 99.0
                cat.loc[backup_mask, "lead_time_hours"] = cat.loc[backup_mask, "lead_time_hours"] * 0.8
            else:
                cat["unit_cost_cny"] = (cat["unit_cost_cny"] * (1.0 + prem_pct)).round(2)
        if inc_cost <= 0.0:
            tot_qty = float(new_bundle.demand_orders["order_qty"].sum()) if not new_bundle.demand_orders.empty else 500.0
            avg_rm = float(cat["unit_cost_cny"].mean()) if not cat.empty else 15.0
            inc_cost = round(tot_qty * avg_rm * prem_pct * 0.5, 2)

    return new_bundle, round(inc_cost, 2)


def evaluate_countermeasures(
    base_forecast: RollingForecastResult,
    specs: list[CountermeasureSpec],
    alert: TwinAlert | None = None,
    thresholds: AlertThresholds | None = None,
    shopfloor_adapter: ShopfloorAdapter | None = None,
    max_iters: int = 2,
    seed: int = 42,
) -> CountermeasureTradeoffReport:
    """批量推演应急对策方案并输出“追加成本 vs 挽回收益”量化权衡矩阵。"""
    t_start = time.monotonic()
    base_fast = base_forecast.fast_result
    base_alerts = evaluate_alerts(base_forecast, thresholds=thresholds)

    base_net_cost = float(base_fast.summary.get("total_cost_cny", 0.0))
    base_otif = float(base_fast.summary.get("otif_ratio", 1.0))
    base_stockout = int(base_fast.summary.get("stockout_orders_count", 0))
    n_orders = max(1, len(base_fast.orders_trace_df))
    avg_order_qty = float(base_fast.orders_trace_df["order_qty"].mean()) if not base_fast.orders_trace_df.empty else 50.0
    unit_val = (
        float(base_forecast.rolling_bundle.products["unit_value"].dropna().mean())
        if not base_forecast.rolling_bundle.products["unit_value"].dropna().empty
        else 150.0
    )
    val_per_order = avg_order_qty * unit_val * 0.35

    outcomes: list[CountermeasureOutcome] = []
    for spec in specs:
        t0 = time.monotonic()
        mod_bundle, inc_action_cost = apply_countermeasure_to_bundle(base_forecast.rolling_bundle, spec)
        sf_overrides = (
            {"wip_snapshot": base_forecast.snapshot_meta["wip_table"]}
            if not base_forecast.snapshot_meta.get("wip_table", pd.DataFrame()).empty
            else None
        )
        mod_fast = run_fast_loop(
            bundle=mod_bundle,
            shopfloor_adapter=shopfloor_adapter,
            max_iters=max_iters,
            seed=seed,
            info_delay_weeks=0,
            shopfloor_overrides=sf_overrides,
            run_id=f"{base_forecast.run_id}__{spec.action_id}",
            validate_contracts=False,
        )
        proj_inv, line_load = _build_projected_inventory_and_line_load(
            mod_bundle, mod_fast, base_forecast.snapshot_meta
        )
        mod_forecast = RollingForecastResult(
            snapshot_id=base_forecast.snapshot_id,
            as_of=base_forecast.as_of,
            horizon_weeks=base_forecast.horizon_weeks,
            run_id=mod_fast.run_id,
            rolling_bundle=mod_bundle,
            fast_result=mod_fast,
            snapshot_meta=base_forecast.snapshot_meta,
            projected_inventory_df=proj_inv,
            line_load_df=line_load,
        )
        mod_alerts = evaluate_alerts(mod_forecast, thresholds=thresholds)

        after_net_cost = float(mod_fast.summary.get("total_cost_cny", 0.0))
        after_otif = float(mod_fast.summary.get("otif_ratio", 1.0))
        after_stockout = int(mod_fast.summary.get("stockout_orders_count", 0))

        saved_stockouts = max(0, base_stockout - after_stockout)
        otif_gain_orders = max(0.0, (after_otif - base_otif) * n_orders)
        net_cost_saving = max(0.0, base_net_cost - after_net_cost)
        recovered_val = round(
            max(net_cost_saving, saved_stockouts * val_per_order + otif_gain_orders * val_per_order * 0.6),
            2,
        )
        net_benefit = round(recovered_val - inc_action_cost, 2)
        roi = round(net_benefit / max(1.0, inc_action_cost), 3)

        outcomes.append(
            CountermeasureOutcome(
                action_id=spec.action_id,
                action_type=spec.action_type,
                name=spec.name,
                incremental_action_cost_cny=inc_action_cost,
                baseline_network_cost_cny=round(base_net_cost, 2),
                after_network_cost_cny=round(after_net_cost, 2),
                network_cost_delta_cny=round(after_net_cost - base_net_cost, 2),
                otif_before=round(base_otif, 4),
                otif_after=round(after_otif, 4),
                otif_delta=round(after_otif - base_otif, 4),
                stockout_orders_before=base_stockout,
                stockout_orders_after=after_stockout,
                saved_stockout_orders=saved_stockouts,
                recovered_value_cny=recovered_val,
                net_benefit_cny=net_benefit,
                roi_ratio=roi,
                remaining_critical_alerts=int(mod_alerts.summary["critical_count"]),
                remaining_total_alerts=int(mod_alerts.summary["active_count"]),
                elapsed_seconds=round(time.monotonic() - t0, 3),
            )
        )

    outcomes.sort(
        key=lambda o: (
            -o.saved_stockout_orders,
            -o.otif_delta,
            -o.net_benefit_cny,
            o.incremental_action_cost_cny,
        )
    )
    recommended = outcomes[0].action_id if outcomes else None
    total_elapsed = round(time.monotonic() - t_start, 3)

    return CountermeasureTradeoffReport(
        snapshot_id=base_forecast.snapshot_id,
        alert_id=alert.alert_id if alert is not None else "MANUAL_BATCH",
        baseline_summary={
            "total_cost_cny": round(base_net_cost, 2),
            "otif_ratio": round(base_otif, 4),
            "stockout_orders_count": base_stockout,
            "critical_alerts": int(base_alerts.summary["critical_count"]),
            "active_alerts": int(base_alerts.summary["active_count"]),
        },
        outcomes=outcomes,
        recommended_action_id=recommended,
        total_elapsed_seconds=total_elapsed,
    )
