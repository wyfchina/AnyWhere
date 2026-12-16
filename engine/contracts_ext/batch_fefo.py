"""进阶行业契约扩展 2：批次、货架期与先到期先出（FEFO）库存消耗引擎（零案例硬编码）。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field, model_validator

from engine.adapters._calendar import resolve_tz, to_aware_dt


class ShelfLifeSpecRecord(BaseModel):
    """物料货架期与临期规则契约。"""

    sku_id: str = Field(min_length=1)
    shelf_life_days: float = Field(gt=0.0)
    min_remaining_shelf_life_days: float = Field(default=0.0, ge=0.0)
    near_expiry_warning_days: float = Field(default=0.0, ge=0.0)
    expiry_scrap_cost_cny_per_unit: float = Field(default=0.0, ge=0.0)
    near_expiry_markdown_pct: float = Field(default=0.0, ge=0.0, le=1.0)
    unit_value_cny: float = Field(default=0.0, ge=0.0)

    @model_validator(mode="after")
    def _check_min_below_shelf_life(self) -> ShelfLifeSpecRecord:
        if self.min_remaining_shelf_life_days >= self.shelf_life_days:
            raise ValueError("min_remaining_shelf_life_days 必须小于 shelf_life_days")
        return self


class BatchLotRecord(BaseModel):
    """带效期属性的库存批次台账契约。"""

    lot_id: str = Field(min_length=1)
    site_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    qty_available: float = Field(ge=0.0)
    produced_at: datetime
    expires_at: datetime
    source_wo_id: str | None = None

    @model_validator(mode="after")
    def _check_expires_after_produced(self) -> BatchLotRecord:
        if self.expires_at <= self.produced_at:
            raise ValueError("expires_at 必须晚于 produced_at")
        return self


class FefoAllocationRecord(BaseModel):
    """FEFO 批次出库分配明细契约。"""

    run_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    site_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    lot_id: str = Field(min_length=1)
    allocated_qty: float = Field(gt=0.0)
    dispatch_at: datetime
    expires_at: datetime
    remaining_shelf_life_days: float = Field(ge=0.0)
    near_expiry_flag: bool = False
    markdown_cost_cny: float = Field(default=0.0, ge=0.0)


class ExpiryScrapRecord(BaseModel):
    """过期或低于最小可发剩余保质期报废明细契约。"""

    run_id: str = Field(min_length=1)
    site_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    lot_id: str = Field(min_length=1)
    expired_qty: float = Field(gt=0.0)
    expired_at: datetime
    reason: Literal["EXPIRED", "BELOW_MIN_SHELF_LIFE"]
    scrap_cost_cny: float = Field(default=0.0, ge=0.0)


@dataclass
class FefoSimulationResult:
    """FEFO 批次与保质期推演完整输出包。"""

    allocations_df: pd.DataFrame
    scrap_df: pd.DataFrame
    unfulfilled_df: pd.DataFrame
    ending_lots_df: pd.DataFrame
    summary: dict[str, Any] = field(default_factory=dict)


def _is_blank(v: Any) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() == ""


def simulate_batch_fefo(
    initial_lots_df: pd.DataFrame,
    outbound_demands_df: pd.DataFrame,
    shelf_life_specs_df: pd.DataFrame,
    inbound_lots_df: pd.DataFrame | None = None,
    horizon_end: Any = None,
    run_id: str = "RUN_FEFO",
    timezone: str = "Asia/Shanghai",
    scrap_below_min_at_horizon_end: bool = True,
) -> FefoSimulationResult:
    """按严格 FEFO（先到期先出）模拟多站点批次消耗、临期折价与过期报废，并验证质量守恒。"""
    tz = resolve_tz(timezone)

    # 1. 校验保质期规格
    specs: dict[str, ShelfLifeSpecRecord] = {}
    for _, r in shelf_life_specs_df.iterrows():
        spec = ShelfLifeSpecRecord.model_validate(
            {
                "sku_id": str(r["sku_id"]),
                "shelf_life_days": float(r["shelf_life_days"]),
                "min_remaining_shelf_life_days": float(r.get("min_remaining_shelf_life_days", 0.0) or 0.0),
                "near_expiry_warning_days": float(r.get("near_expiry_warning_days", 0.0) or 0.0),
                "expiry_scrap_cost_cny_per_unit": float(r.get("expiry_scrap_cost_cny_per_unit", 0.0) or 0.0),
                "near_expiry_markdown_pct": float(r.get("near_expiry_markdown_pct", 0.0) or 0.0),
                "unit_value_cny": float(r.get("unit_value_cny", 0.0) or 0.0),
            }
        )
        specs[spec.sku_id] = spec

    def _parse_lot_row(row: pd.Series) -> dict[str, Any]:
        sku = str(row["sku_id"])
        if sku not in specs:
            raise ValueError(f"批次 {row['lot_id']} 的 SKU={sku} 缺少保质期规则定义")
        spec = specs[sku]
        prod_dt = to_aware_dt(row["produced_at"], tz)
        exp_raw = row.get("expires_at")
        exp_dt = (
            prod_dt + timedelta(days=spec.shelf_life_days)
            if _is_blank(exp_raw)
            else to_aware_dt(exp_raw, tz)
        )
        rec = BatchLotRecord.model_validate(
            {
                "lot_id": str(row["lot_id"]),
                "site_id": str(row["site_id"]),
                "sku_id": sku,
                "qty_available": float(row["qty_available"]),
                "produced_at": prod_dt,
                "expires_at": exp_dt,
                "source_wo_id": None if _is_blank(row.get("source_wo_id")) else str(row["source_wo_id"]),
            }
        )
        return {
            "lot_id": rec.lot_id,
            "site_id": rec.site_id,
            "sku_id": rec.sku_id,
            "qty_available": float(rec.qty_available),
            "produced_dt": rec.produced_at,
            "expires_dt": rec.expires_at,
            "source_wo_id": rec.source_wo_id,
        }

    lots_pool: list[dict[str, Any]] = []
    initial_qty_total = 0.0
    if not initial_lots_df.empty:
        for _, lr in initial_lots_df.iterrows():
            parsed = _parse_lot_row(lr)
            initial_qty_total += parsed["qty_available"]
            if parsed["qty_available"] > 1e-9:
                lots_pool.append(parsed)

    # 2. 构建按时间排序的事件流（0=入库批次, 1=出库需求）
    events: list[tuple[datetime, int, str, Any]] = []
    inbound_qty_total = 0.0
    if inbound_lots_df is not None and not inbound_lots_df.empty:
        for _, ir in inbound_lots_df.iterrows():
            parsed = _parse_lot_row(ir)
            avail_at = (
                parsed["produced_dt"]
                if _is_blank(ir.get("available_at"))
                else to_aware_dt(ir["available_at"], tz)
            )
            inbound_qty_total += parsed["qty_available"]
            events.append((avail_at, 0, parsed["lot_id"], parsed))

    total_demand_qty = 0.0
    if not outbound_demands_df.empty:
        for _, dr in outbound_demands_df.iterrows():
            d_dt = to_aware_dt(dr["dispatch_at"], tz)
            d_qty = max(0.0, float(dr["qty"]))
            total_demand_qty += d_qty
            override = _is_blank(dr.get("min_remaining_days_override"))
            req = {
                "trace_id": str(dr["trace_id"]),
                "site_id": str(dr["site_id"]),
                "sku_id": str(dr["sku_id"]),
                "qty": d_qty,
                "dispatch_dt": d_dt,
                "min_override": None if override else float(dr["min_remaining_days_override"]),
            }
            events.append((d_dt, 1, req["trace_id"], req))

    events.sort(key=lambda item: (item[0], item[1], item[2]))

    alloc_rows: list[dict[str, Any]] = []
    scrap_rows: list[dict[str, Any]] = []
    unfulfilled_rows: list[dict[str, Any]] = []

    def _sweep_expired(at_dt: datetime, include_below_min: bool = False) -> None:
        for lot in lots_pool:
            if lot["qty_available"] <= 1e-9:
                continue
            spec = specs[lot["sku_id"]]
            reason: Literal["EXPIRED", "BELOW_MIN_SHELF_LIFE"] | None = None
            if lot["expires_dt"] <= at_dt:
                reason = "EXPIRED"
            elif include_below_min:
                rem_days = (lot["expires_dt"] - at_dt).total_seconds() / 86400.0
                if rem_days < spec.min_remaining_shelf_life_days:
                    reason = "BELOW_MIN_SHELF_LIFE"
            if reason is not None:
                qty_s = round(float(lot["qty_available"]), 6)
                lot["qty_available"] = 0.0
                cost_s = round(qty_s * spec.expiry_scrap_cost_cny_per_unit, 2)
                rec = ExpiryScrapRecord.model_validate(
                    {
                        "run_id": run_id,
                        "site_id": lot["site_id"],
                        "sku_id": lot["sku_id"],
                        "lot_id": lot["lot_id"],
                        "expired_qty": qty_s,
                        "expired_at": at_dt,
                        "reason": reason,
                        "scrap_cost_cny": cost_s,
                    }
                )
                scrap_rows.append({**rec.model_dump(), "expired_at": rec.expired_at.isoformat()})

    # 3. 逐事件推演
    max_event_dt: datetime | None = events[-1][0] if events else None
    for ev_dt, kind, _, payload in events:
        if kind == 0:
            if payload["qty_available"] > 1e-9:
                lots_pool.append(payload)
            continue

        _sweep_expired(ev_dt, include_below_min=False)
        site_id = payload["site_id"]
        sku = payload["sku_id"]
        if sku not in specs:
            raise ValueError(f"出库需求 {payload['trace_id']} 的 SKU={sku} 缺少保质期规则定义")
        spec = specs[sku]
        min_req_days = max(
            spec.min_remaining_shelf_life_days,
            float(payload["min_override"]) if payload["min_override"] is not None else 0.0,
        )

        # 严格 FEFO 排序：expires_at ASC -> produced_at ASC -> lot_id ASC
        same_key_lots = [
            lot
            for lot in lots_pool
            if lot["site_id"] == site_id and lot["sku_id"] == sku and lot["qty_available"] > 1e-9
        ]
        same_key_lots.sort(key=lambda x: (x["expires_dt"], x["produced_dt"], x["lot_id"]))

        need = float(payload["qty"])
        allocated_for_demand = 0.0
        ineligible_qty = 0.0

        for lot in same_key_lots:
            rem_days = (lot["expires_dt"] - ev_dt).total_seconds() / 86400.0
            if rem_days + 1e-9 < min_req_days:
                ineligible_qty += lot["qty_available"]
                continue
            if need <= 1e-9:
                continue
            take = min(need, lot["qty_available"])
            lot["qty_available"] -= take
            need -= take
            allocated_for_demand += take

            near_flag = rem_days < spec.near_expiry_warning_days
            base_val = spec.unit_value_cny if spec.unit_value_cny > 0 else spec.expiry_scrap_cost_cny_per_unit
            md_cost = round(take * base_val * spec.near_expiry_markdown_pct, 2) if near_flag else 0.0
            rec = FefoAllocationRecord.model_validate(
                {
                    "run_id": run_id,
                    "trace_id": payload["trace_id"],
                    "site_id": site_id,
                    "sku_id": sku,
                    "lot_id": lot["lot_id"],
                    "allocated_qty": round(take, 6),
                    "dispatch_at": ev_dt,
                    "expires_at": lot["expires_dt"],
                    "remaining_shelf_life_days": round(max(0.0, rem_days), 4),
                    "near_expiry_flag": near_flag,
                    "markdown_cost_cny": md_cost,
                }
            )
            alloc_rows.append(
                {
                    **rec.model_dump(),
                    "dispatch_at": rec.dispatch_at.isoformat(),
                    "expires_at": rec.expires_at.isoformat(),
                }
            )

        if need > 1e-6:
            unfulfilled_rows.append(
                {
                    "run_id": run_id,
                    "trace_id": payload["trace_id"],
                    "site_id": site_id,
                    "sku_id": sku,
                    "requested_qty": round(float(payload["qty"]), 4),
                    "allocated_qty": round(allocated_for_demand, 4),
                    "shortage_qty": round(need, 4),
                    "on_hand_ineligible_qty": round(ineligible_qty, 4),
                    "shelf_life_stockout_flag": bool(ineligible_qty > 1e-6),
                }
            )

    # 4. 视界末过期/不可售清扫与质量守恒校验
    end_dt: datetime | None = (
        to_aware_dt(horizon_end, tz)
        if not _is_blank(horizon_end)
        else max_event_dt
    )
    if end_dt is not None:
        _sweep_expired(end_dt, include_below_min=scrap_below_min_at_horizon_end)

    ending_rows = [
        {
            "lot_id": lot["lot_id"],
            "site_id": lot["site_id"],
            "sku_id": lot["sku_id"],
            "qty_available": round(float(lot["qty_available"]), 6),
            "produced_at": lot["produced_dt"].isoformat(),
            "expires_at": lot["expires_dt"].isoformat(),
            "source_wo_id": lot["source_wo_id"] or "",
        }
        for lot in lots_pool
        if lot["qty_available"] > 1e-9
    ]

    alloc_df = pd.DataFrame(
        alloc_rows,
        columns=[
            "run_id",
            "trace_id",
            "site_id",
            "sku_id",
            "lot_id",
            "allocated_qty",
            "dispatch_at",
            "expires_at",
            "remaining_shelf_life_days",
            "near_expiry_flag",
            "markdown_cost_cny",
        ],
    )
    scrap_df = pd.DataFrame(
        scrap_rows,
        columns=[
            "run_id",
            "site_id",
            "sku_id",
            "lot_id",
            "expired_qty",
            "expired_at",
            "reason",
            "scrap_cost_cny",
        ],
    )
    unfulfilled_df = pd.DataFrame(
        unfulfilled_rows,
        columns=[
            "run_id",
            "trace_id",
            "site_id",
            "sku_id",
            "requested_qty",
            "allocated_qty",
            "shortage_qty",
            "on_hand_ineligible_qty",
            "shelf_life_stockout_flag",
        ],
    )
    ending_lots_df = pd.DataFrame(
        ending_rows,
        columns=[
            "lot_id",
            "site_id",
            "sku_id",
            "qty_available",
            "produced_at",
            "expires_at",
            "source_wo_id",
        ],
    )

    alloc_qty_total = float(alloc_df["allocated_qty"].sum()) if not alloc_df.empty else 0.0
    scrap_qty_total = float(scrap_df["expired_qty"].sum()) if not scrap_df.empty else 0.0
    ending_qty_total = float(ending_lots_df["qty_available"].sum()) if not ending_lots_df.empty else 0.0
    cons_delta = (initial_qty_total + inbound_qty_total) - (alloc_qty_total + scrap_qty_total + ending_qty_total)
    conservation_ok = abs(cons_delta) < 1e-4

    near_df = alloc_df[alloc_df["near_expiry_flag"]] if not alloc_df.empty else pd.DataFrame()
    short_total = float(unfulfilled_df["shortage_qty"].sum()) if not unfulfilled_df.empty else 0.0
    shelf_short = (
        float(unfulfilled_df.loc[unfulfilled_df["shelf_life_stockout_flag"], "shortage_qty"].sum())
        if not unfulfilled_df.empty
        else 0.0
    )

    summary = {
        "run_id": run_id,
        "total_demand_qty": round(total_demand_qty, 4),
        "allocated_qty": round(alloc_qty_total, 4),
        "fefo_fill_rate": round(alloc_qty_total / max(1e-9, total_demand_qty), 4) if total_demand_qty > 0 else 1.0,
        "shortage_qty": round(short_total, 4),
        "shortage_due_to_shelf_life_qty": round(shelf_short, 4),
        "expired_scrap_qty": round(scrap_qty_total, 4),
        "expired_scrap_cost_cny": round(float(scrap_df["scrap_cost_cny"].sum()), 2) if not scrap_df.empty else 0.0,
        "near_expiry_allocated_qty": round(float(near_df["allocated_qty"].sum()), 4) if not near_df.empty else 0.0,
        "near_expiry_markdown_cost_cny": round(float(near_df["markdown_cost_cny"].sum()), 2) if not near_df.empty else 0.0,
        "avg_remaining_shelf_life_days": round(float(alloc_df["remaining_shelf_life_days"].mean()), 2)
        if not alloc_df.empty
        else 0.0,
        "ending_usable_qty": round(ending_qty_total, 4),
        "conservation_ok": conservation_ok,
        "conservation_delta": round(cons_delta, 6),
    }
    return FefoSimulationResult(
        allocations_df=alloc_df,
        scrap_df=scrap_df,
        unfulfilled_df=unfulfilled_df,
        ending_lots_df=ending_lots_df,
        summary=summary,
    )
