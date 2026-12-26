"""NO 适配层（2.5c-S2 → S3 切流）：S&OP 数据包 → NO IR → NO 内核 → ``SopPlanResult``。

本模块是 2.5c 的**切流入口**：S3 起 ``/api/sop/*``、``engine/sop/calibrator.py``、
``scripts/run_sop_18m.py`` 与 ``engine/sop/__init__.py`` 的同名再导出全部走本模块（底层
``engine/no/kernel.py``）；legacy ``engine/sop/planner.py`` 已于 2.5c-S4 退场（删除）。

## 职责边界

* 输入：``CaseBundle`` + ``SopRunConfig`` + ``SopDataPackage``（缺省时现算）+ 可选 ``constraint_hooks``。
* 输出：与已退场的 ``engine.sop.planner.solve_sop_plan`` 同构的 ``SopPlanResult``（六张台账 + summary +
  成本分解 + 稳定性指标 + 诊断 + IIS）。

## 已拍板口径（2.5c）

* **N1**：``flex_mfg_cny`` / ``overflow_rent_cny`` 按 IR 单价逐期精算（增班固定费、加班工时费、
  溢流仓单托租金，均按当期 ``capacity_scale`` 折算）；非经营罚金（诊断松弛 / 锁定工单缺口 /
  冻结区偏离 / 防抖动 / 产能阻尼）不按期分摊，汇总为 ``unallocated_penalty_cny`` 并写 warnings。
* **N2**：产能 / 库容 / 运力利用率的分母一律取 IR（产线工时、仓库吞吐上限、长协配额）。
* **N4**：诊断优先复用 ``build_sop_diagnostics``；NO 侧无语义对应的键（如产线工时硬冲突松弛）
  不臆造，以空列表 + warnings 披露。
* **hooks**：仅翻译 ``FirmWorkOrderLock``（经 ``cfg.firm_work_orders`` 走 NO 原生 ``firm_orders``）、
  ``SingleSourceCustomerHook``（→ ``SINGLE_SOURCE`` 规则）与 ``SupplierMoqHook``
  （→ 按供应边逐条的 ``MOQ`` 规则，``edge_ids`` 作用域，2.5c 拍板①）；任何未知 hook 一律 fail-closed。
* **bundle.events**：已知 ``FacilityStateChange`` 停线 / 关仓翻译为 ``no_outage_windows``；
  未知事件类型、未知作用对象一律 fail-closed。

## 混合计划桶（``hybrid_12w_15m``，2.5c 拍板⑤）

* 前 3 个月各拆 4 个周桶 ``W01..W12``（按月内天数 4 等分取整、**日粒度首尾相接且不重叠**——
  NO 编译器要求 ``起 > 上一桶止``；``capacity_scale=0.25`` 沿用 legacy，``days`` 取各桶真实天数，
  ``bucket_type=WEEK``），后 15 个月沿用月桶 ``M04..M18``；
  期间数 ≤ 3 时退回全月桶（与 legacy ``_build_planning_buckets`` 一致）。
* 需求：**严格以 ``pkg.monthly_demand_plan`` 为需求总量真相源**（2026-12-26 拍板 B2），
  前 3 个月按**周桶天数占该月天数比例**分摊进该月各桶；``bundle.demand_orders``
  不作为需求来源，只做合计一致性披露。
* 锁定工单：按 legacy 逐桶下限 ``firm_qty × 桶 capacity_scale`` 展开到该月各桶。
* 班次分档期间专属行：按 legacy 取所属月系数，展开到该月各周桶标签。
* 六张会议台账按 ``M01..M18`` 归集（NO 结果表先按月归并再走既有台账构造）：
  流量 / 成本求和、库存取首桶期初 + 末桶期末、峰值取 max、比率重算，
  增班与溢流仓按桶 ``capacity_scale`` 折算后再求和（与 NO 目标项口径一致）。
* 周桶明细保留在 ``summary["weekly_bucket_detail"]``（增量键，不改既有键）。
* **fail-closed**：hybrid 下存在上期基线（冻结区 / 防抖动为 legacy 月合计口径，NO 为逐期口径，
  无法忠实表达）时显式失败。

## 已知口径差异（全部在返回值 warnings 中披露，量化结果见 docs/evidence/phase2/no-cutover/）

1. 需求落点：legacy 在 DC 满足需求并按城配池总量计费；NO 需求落在客户站点，经末端车道发运。
2. legacy 采购单价额外加 1.5 元/件，NO 采购成本只取 ``supply_edges.unit_cost_cny``。
3. legacy 对无库存策略的 (站点, SKU) 仍按默认月持货费率计价，NO 无策略即按 0 计价。
4. legacy 安全库存软约束（15 元/件）未翻译；NO 侧 ``SafetyStockModule`` 本轮不启用。
5. legacy 缺货罚金按 SKU 逐个取 ``max(策略罚金, 售价×倍数, 货值×2)``，NO 只有一个默认罚金。
6. legacy 的 ``mip_gap`` / ``solver_threads`` 在 NO 侧无对应配置项（``kpi_max_mip_gap`` 只管 KPI 门禁）。
7. 停线事件在 NO 侧按「产量 ≤ 系数 × 产线紧界」折减，与 legacy「可用工时按系数折减」在多 SKU
   产线上不等价。
"""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import pandas as pd

from engine.adapters._calendar import extract_closed_intervals_by_object, resolve_tz, to_aware_dt
from engine.no.assumptions import refresh_unmodeled_assumptions
from engine.no.compiler import compile_no_model_input
from engine.no.compiler_l1 import attach_no_l1
from engine.no.contracts import NoPlanResult, NoRunConfig
from engine.no.ir import (
    BUCKET_TYPE_MONTH,
    BUCKET_TYPE_WEEK,
    OUTAGE_TARGET_LINE,
    OUTAGE_TARGET_SITE,
    OUTAGE_TARGET_SUPPLIER,
    RULE_TYPE_MOQ,
    RULE_TYPE_SINGLE_SOURCE,
    SHARE_SCOPE_DIST_LANE,
    SHARE_SCOPE_SUPPLY_EDGE,
    NoBusinessRule,
    NoModelInput,
    NoOutageWindow,
    NoPeriod,
    NoShareBound,
    NoSupplyEdge,
    period_capacity_scale,
    period_days_of,
)
from engine.no.kernel import run_no_plan
from engine.no.module_registry import default_l1_modules
from engine.no.modules.custom_constraints import CustomConstraintsModule
from engine.no.modules.flow_balance import TIE_COST_LABEL
from engine.no.modules.outage_windows import OutageWindowsModule
from engine.no.modules.share_bounds import ShareBoundsModule
from engine.scenario_loader import CaseBundle, convert_legacy_to_graph_edges
from engine.sop.contracts import (
    STRATEGY_PRESETS,
    PreviousPlanBaseline,
    SopDataPackage,
    SopPlanResult,
    SopRunConfig,
    SopStrategyPreset,
    build_sop_data_package,
)
from engine.sop.diagnostics import build_iis_report_from_no_iis, build_sop_diagnostics
from engine.sop.hooks import SingleSourceCustomerHook, SupplierMoqHook
from engine.sop.solver_backend import SolverPreference

__all__ = [
    "compare_sop_strategies_via_no",
    "diagnose_sop_infeasibility_via_no",
    "solve_sop_plan_via_no",
]

#: 本轮适配层支持的粒度（月桶 + 2.5c 拍板⑤的周/月混合桶）
_SUPPORTED_GRANULARITIES: tuple[str, ...] = ("monthly_18", "hybrid_12w_15m")
_HYBRID_GRANULARITY = "hybrid_12w_15m"
#: hybrid 下前 3 个月拆周桶、每月 4 个（与 legacy ``_build_planning_buckets`` 一致）
_HYBRID_WEEK_MONTHS = 3
_WEEKS_PER_MONTH = 4
_HYBRID_WEEK_CAPACITY_SCALE = 0.25

#: 2.5c 拍板⑧：策略预设已迁入 ``engine.sop.contracts``，本模块直接复用共享定义
_STRATEGY_PRESETS: dict[str, dict[str, Any]] = STRATEGY_PRESETS

#: legacy 成本分解的 8 个键（顺序与 planner 一致）
_LEGACY_COST_KEYS: tuple[str, ...] = (
    "procurement_cost_cny",
    "manufacturing_cost_cny",
    "extra_shift_and_overtime_cny",
    "subcontract_cost_cny",
    "holding_and_handling_cny",
    "overflow_warehouse_rent_cny",
    "contract_transport_cny",
    "spot_transport_cny",
)

#: NO 侧非经营罚金（不按期分摊，汇总为未分摊余额）
_PENALTY_LABELS: tuple[str, ...] = (
    "诊断松弛惩罚",
    "锁定工单缺口惩罚",
    "冻结区偏离惩罚",
    "防抖动惩罚",
    "产能调整阻尼",
)

#: legacy 持货口径 = 年费率 × 货值 / 12；NO = 年费率 × 货值 × period_days / basis
#: 2026-12-26 拍板：基数由 360 统一改为 365（对齐 2.2 拍板与 NO 引擎默认口径）
_HOLDING_DAY_COUNT_BASIS = 365.0

#: 与 legacy 的静态口径差异（每次运行都在 warnings 中披露，S3 逐项量化）
_STATIC_CALIBER_WARNINGS: tuple[str, ...] = (
    "采购口径：legacy 在 supply_edges.unit_cost_cny 之上固定叠加 1.5 元/件入厂物流附加，"
    "NO 采购成本只取单价，procurement_cost_cny 因此低于 legacy。",
    "装卸口径：legacy 只计工厂入库、DC 入库与 DC 出库装卸；NO 对每个有库容记录的站点同时计入库与"
    "出库装卸（含工厂出库），holding_and_handling_cny 因此高于 legacy。",
    "持货费率口径：legacy 对无 inventory_policies 的 (站点, SKU) 使用默认月费率（工厂成品 2.0 / "
    "工厂原料 0.5 / DC 成品 2.5，下限 0.2 / 0.08 / 0.3）并按桶 capacity_scale 折算；"
    "NO 无策略即按 0 计价。",
    "安全库存口径：legacy 的安全库存软约束（15 元/件惩罚）未翻译，NO 侧 SafetyStockModule 本轮不启用。",
)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _classify_load_level(util_ratio: float, overflow_used: bool) -> str:
    """与 legacy ``planner._classify_load_level`` 逐字一致（S4 起由冻结基线测试守护）。"""
    if overflow_used or util_ratio > 1.001:
        return "OVERFLOW"
    if util_ratio >= 0.90:
        return "CRITICAL"
    if util_ratio >= 0.75:
        return "WARN"
    return "OK"


def _table(result: NoPlanResult, name: str) -> pd.DataFrame:
    frame = result.tables.get(name)
    return frame if frame is not None else pd.DataFrame()


def _effective_edges(bundle: CaseBundle) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """返回（供应边, 制造边, 分销边）；三张图边全空时按旧表严格无兜底转换（与 legacy 同口径）。

    适配层的视图组装、事件翻译与结果翻译必须读同一份边表，否则手工夹具（旧表、无图边）下
    NO 模型用转换后的边、而台账翻译读空边表，会静默产出空台账。
    """
    sup_edges = bundle.supply_edges
    mfg_edges = bundle.manufacturing_edges
    dist_edges = bundle.distribution_edges
    if sup_edges.empty and mfg_edges.empty and dist_edges.empty:
        sup_edges, mfg_edges, dist_edges = convert_legacy_to_graph_edges(
            bundle.sites,
            bundle.products,
            bundle.bom,
            bundle.supplier_catalog,
            bundle.production_lines,
            bundle.sourcing_rules,
            bundle.transport_lanes,
        )
    return sup_edges, mfg_edges, dist_edges


def _sum_by(frame: pd.DataFrame, value_col: str, key_col: str = "period") -> dict[str, float]:
    """按期间标签汇总数值列。"""
    out: dict[str, float] = {}
    if frame.empty or value_col not in frame.columns or key_col not in frame.columns:
        return out
    for rec in frame[[key_col, value_col]].to_dict("records"):
        key = str(rec[key_col])
        out[key] = out.get(key, 0.0) + float(rec[value_col] or 0.0)
    return out


def _sku_sets(bundle: CaseBundle, pkg: SopDataPackage) -> tuple[list[str], list[str]]:
    """按 legacy 口径推导成品 / 原料 SKU 集合。"""
    bom = bundle.bom
    bom_parents: set[str] = set()
    rm_set: set[str] = set()
    if not bom.empty:
        bom_parents = {str(x) for x in bom["finished_sku_id"].tolist()}
        rm_set = {str(x) for x in bom["component_sku_id"].tolist()}
    dem_skus = (
        {str(x) for x in pkg.monthly_demand_plan["sku_id"].tolist()}
        if not pkg.monthly_demand_plan.empty
        else set()
    )
    sup_edges, mfg_edges, _ = _effective_edges(bundle)
    mfg_skus = (
        {str(x) for x in mfg_edges["sku_id"].tolist()} if not mfg_edges.empty else set()
    )
    fg_skus = sorted(bom_parents | dem_skus | mfg_skus)
    if not fg_skus:
        fg_skus = [str(x) for x in bundle.products["sku_id"].tolist()]
    sup_raw = (
        {str(x) for x in sup_edges["raw_sku_id"].tolist()} if not sup_edges.empty else set()
    )
    rm_skus = sorted(rm_set | sup_raw)
    return fg_skus, rm_skus


def _bucket_availability(
    blocks: list[tuple[Any, Any]],
    month: Any,
) -> float:
    """单桶可用系数（与 ``planner._period_availability`` 同式）。"""
    if not blocks:
        return 1.0
    total_h = max(1.0, (month.end_at - month.start_at).total_seconds() / 3600.0)
    closed_h = 0.0
    for start, end in blocks:
        overlap_start = max(month.start_at, start)
        overlap_end = min(month.end_at, end)
        if overlap_end > overlap_start:
            closed_h += (overlap_end - overlap_start).total_seconds() / 3600.0
    return max(0.05, min(1.0, 1.0 - closed_h / total_h))


# ---------------------------------------------------------------------------
# 输入翻译：期间 / 需求 / 配置 / 事件 / hooks
# ---------------------------------------------------------------------------


def _build_periods(months: list[Any]) -> tuple[NoPeriod, ...]:
    """月桶 → NO 显式期间。

    ``days=None`` + ``capacity_scale=1.0`` 使 ``period_capacity_scale`` 恒为 1.0，
    与 legacy 月桶 ``capacity_scale=1.0`` 完全一致（不引入按自然月天数的折算）。
    """
    periods: list[NoPeriod] = []
    for index, month in enumerate(months):
        periods.append(
            NoPeriod(
                index=index,
                label=month.period_id,
                start_date=month.start_at.date().isoformat(),
                end_date=month.end_at.date().isoformat(),
                days=None,
                capacity_scale=1.0,
                bucket_type=BUCKET_TYPE_MONTH,
            )
        )
    return tuple(periods)


def _build_period_plan(
    months: list[Any], granularity: str
) -> tuple[tuple[NoPeriod, ...], dict[str, str], dict[str, tuple[NoPeriod, ...]]]:
    """按粒度生成 NO 期间，并返回「桶标签 → 月标签」「月标签 → 该月各桶」两张映射。

    * ``monthly_18``：直接用 ``_build_periods``（月桶，``capacity_scale=1.0``）。
    * ``hybrid_12w_15m``：前 3 个月各拆 4 个周桶 ``W01..W12``（按月内天数 4 等分取整、日粒度
      首尾相接且不重叠——NO 编译器要求「起 > 上一桶止」；``capacity_scale=0.25`` 沿用 legacy，
      ``days`` 取各桶真实天数），其余月份沿用月桶；期间数 ≤ 3 时退回全月桶（与 legacy 一致）。
    """
    if granularity not in _SUPPORTED_GRANULARITIES:
        raise ValueError(
            f"适配层不支持 granularity={granularity!r}（支持 {_SUPPORTED_GRANULARITIES}）"
        )
    if granularity != _HYBRID_GRANULARITY or len(months) <= _HYBRID_WEEK_MONTHS:
        monthly = _build_periods(months)
        bucket_month = {period.label: period.label for period in monthly}
        buckets_by_month = {
            month.period_id: (period,) for month, period in zip(months, monthly, strict=True)
        }
        return monthly, bucket_month, buckets_by_month

    periods: list[NoPeriod] = []
    bucket_month: dict[str, str] = {}
    buckets_by_month: dict[str, tuple[NoPeriod, ...]] = {}
    week_counter = 0
    for index, month in enumerate(months):
        if index >= _HYBRID_WEEK_MONTHS:
            period = NoPeriod(
                index=len(periods),
                label=month.period_id,
                start_date=month.start_at.date().isoformat(),
                end_date=month.end_at.date().isoformat(),
                days=None,
                capacity_scale=1.0,
                bucket_type=BUCKET_TYPE_MONTH,
            )
            periods.append(period)
            bucket_month[period.label] = month.period_id
            buckets_by_month[month.period_id] = (period,)
            continue

        span_days = (month.end_at.date() - month.start_at.date()).days + 1
        offsets = [round(span_days * week / _WEEKS_PER_MONTH) for week in range(_WEEKS_PER_MONTH + 1)]
        month_buckets: list[NoPeriod] = []
        for week in range(_WEEKS_PER_MONTH):
            start_date = month.start_at.date() + timedelta(days=offsets[week])
            end_date = month.start_at.date() + timedelta(days=offsets[week + 1] - 1)
            week_counter += 1
            period = NoPeriod(
                index=len(periods),
                label=f"W{week_counter:02d}",
                start_date=start_date.isoformat(),
                end_date=end_date.isoformat(),
                days=offsets[week + 1] - offsets[week],
                capacity_scale=_HYBRID_WEEK_CAPACITY_SCALE,
                bucket_type=BUCKET_TYPE_WEEK,
            )
            periods.append(period)
            month_buckets.append(period)
            bucket_month[period.label] = month.period_id
        buckets_by_month[month.period_id] = tuple(month_buckets)
    return tuple(periods), bucket_month, buckets_by_month


def _build_demand_orders(
    bundle: CaseBundle,
    pkg: SopDataPackage,
    months: list[Any],
) -> tuple[pd.DataFrame, list[str], dict[str, float]]:
    """把 S&OP 月度需求计划翻译成 NO 的 ``demand_orders``。

    需求落点取 ``customer_or_region_id``（NO 原生语义：需求站点不允许持货、必须有入向车道）；
    交期落在目标月桶内，因此 NO 的「按交期落桶」与 legacy 的月度需求口径一致。
    """
    warnings: list[str] = []
    plan = pkg.monthly_demand_plan
    site_ids = {str(x) for x in bundle.sites["site_id"].tolist()}
    month_labels = {month.period_id for month in months}
    horizon_start = months[0].start_at.date().isoformat()

    rows: list[dict[str, Any]] = []
    price_by_sku: dict[str, float] = {}
    if not plan.empty:
        for rec in plan.to_dict("records"):
            period_id = str(rec["period_id"])
            if period_id not in month_labels:
                raise ValueError(
                    f"月度需求计划的期间 {period_id} 不在规划期内（{sorted(month_labels)[:3]}…）"
                )
            customer = str(rec.get("customer_or_region_id") or "")
            if customer not in site_ids:
                raise ValueError(
                    f"月度需求计划的客户/区域 {customer!r} 未登记为站点；"
                    "NO 要求需求站点存在入向车道且不持货，无法退化为 DC 落点"
                )
            sku = str(rec["sku_id"])
            qty = float(rec["forecast_qty"])
            price_by_sku[sku] = float(rec.get("unit_selling_price_cny", 100.0))
            if qty <= 0:
                continue
            rows.append(
                {
                    "trace_id": f"SOP|{period_id}|{customer}|{sku}",
                    "customer_id": customer,
                    "sku_id": sku,
                    "order_qty": qty,
                    "order_created_at": horizon_start,
                    "customer_due_at": next(
                        month.end_at.date().isoformat()
                        for month in months
                        if month.period_id == period_id
                    ),
                }
            )
    if not rows:
        raise ValueError("月度需求计划为空或全为 0，无法生成 NO 需求")
    frame = pd.DataFrame(rows)
    warnings.append(
        "需求口径：NO 需求落在客户站点（customer_or_region_id），经末端车道发运；"
        "legacy 在 DC 满足需求并按城配池总量计费。"
    )
    return frame, warnings, price_by_sku


def _build_demand_orders_hybrid(
    bundle: CaseBundle,
    pkg: SopDataPackage,
    months: list[Any],
    buckets_by_month: dict[str, tuple[NoPeriod, ...]],
) -> tuple[pd.DataFrame, list[str], dict[str, float]]:
    """hybrid 需求（2026-12-26 拍板 B2）：**严格以 ``pkg.monthly_demand_plan`` 为需求总量真相源**。

    * 前 3 个月按「周桶天数 / 该月各桶天数之和」拆进 ``W01..W12``，其余月份保持月桶，全期总量守恒。
    * ``bundle.demand_orders`` **不再**作为需求来源：局部散单不得覆盖月度共识预测；
      存在明细订单时只做合计一致性披露（不静默丢弃、不按交期落桶）。
    """
    warnings: list[str] = []
    site_ids = {str(x) for x in bundle.sites["site_id"].tolist()}
    horizon_start = months[0].start_at.date()
    plan = pkg.monthly_demand_plan

    price_by_sku: dict[str, float] = {}
    if not plan.empty:
        for rec in plan.to_dict("records"):
            price_by_sku[str(rec["sku_id"])] = float(rec.get("unit_selling_price_cny", 100.0))

    if plan.empty:
        raise ValueError("月度需求计划为空，无法生成 NO 需求（hybrid 以月度需求计划为需求总量真相源）")

    rows: list[dict[str, Any]] = []
    for rec in plan.to_dict("records"):
        period_id = str(rec["period_id"])
        buckets = buckets_by_month.get(period_id)
        if buckets is None:
            raise ValueError(f"月度需求计划的期间 {period_id} 不在规划期内")
        customer = str(rec.get("customer_or_region_id") or "")
        if customer not in site_ids:
            raise ValueError(
                f"月度需求计划的客户/区域 {customer!r} 未登记为站点；"
                "NO 要求需求站点存在入向车道且不持货，无法退化为 DC 落点"
            )
        sku = str(rec["sku_id"])
        qty = float(rec["forecast_qty"])
        if qty <= 0:
            continue
        total_days = float(sum(period_days_of(bucket) for bucket in buckets))
        for bucket in buckets:
            share = period_days_of(bucket) / total_days
            rows.append(
                {
                    "trace_id": f"SOP|{bucket.label}|{customer}|{sku}",
                    "customer_id": customer,
                    "sku_id": sku,
                    "order_qty": qty * share,
                    "order_created_at": horizon_start.isoformat(),
                    "customer_due_at": bucket.end_date,
                }
            )
    if not rows:
        raise ValueError("月度需求计划为空或全为 0，无法生成 NO 需求")
    warnings.append(
        "hybrid 需求口径：以月度需求计划为需求总量真相源，前 3 个月按「周桶天数 / 该月各桶天数之和」"
        "分摊进该月各桶（2026-12-26 拍板 B2）。"
    )

    orders = getattr(bundle, "demand_orders", None)
    if orders is not None and not orders.empty:
        plan_total = float(plan["forecast_qty"].sum())
        order_total = float(orders["order_qty"].sum())
        warnings.append(
            f"hybrid 需求口径：案例含 {len(orders)} 条明细订单（合计 {order_total:,.2f} 件），"
            f"本轮不作为需求来源，需求总量取月度需求计划合计 {plan_total:,.2f} 件"
            "（局部散单不覆盖月度共识预测）。"
        )
        if abs(plan_total - order_total) > 1e-6:
            warnings.append(
                f"hybrid 需求口径：明细订单合计 {order_total:,.2f} 件与月度需求计划合计 "
                f"{plan_total:,.2f} 件不一致，本轮以月度需求计划为准。"
            )

    warnings.append(
        "需求落点：NO 需求落在客户站点，经末端车道发运；legacy 在 DC 满足需求并按城配池总量计费。"
    )
    return pd.DataFrame(rows), warnings, price_by_sku


def _build_no_config(
    cfg: SopRunConfig,
    preset: dict[str, Any],
    periods: tuple[NoPeriod, ...],
    price_by_sku: dict[str, float],
    sku_val: dict[str, float],
) -> tuple[NoRunConfig, list[str]]:
    """``SopRunConfig`` → ``NoRunConfig``（无法映射的项写入 warnings）。"""
    warnings: list[str] = []
    penalties = [
        max(price_by_sku.get(sku, 150.0) * cfg.shortage_penalty_multiplier, sku_val.get(sku, 100.0) * 2.0)
        for sku in sorted(price_by_sku)
    ]
    default_penalty = max(penalties) if penalties else None
    if not cfg.require_full_demand_fulfillment:
        warnings.append(
            "缺货罚金口径：legacy 按 SKU 逐个取 max(策略罚金, 售价×倍数, 货值×2)，"
            f"NO 只支持单一默认罚金，本轮取各 SKU 上界 {default_penalty}。"
        )
    warnings.append(
        f"持货口径：legacy = 年费率×货值/12（等价 30/360），NO = 年费率×货值×{30}/"
        f"{_HOLDING_DAY_COUNT_BASIS:g}（2026-12-26 拍板基数 365，NO 侧持货成本略低于 360 基数）。"
    )
    warnings.append(
        "solver_threads / mip_gap 在 NO 侧无对应配置项：mip_gap 仅映射为 kpi_max_mip_gap，"
        "求解器 gap 沿用 NO 默认 0.005。"
    )
    config = NoRunConfig(
        period_days=30,
        num_periods=len(periods),
        start_date=date.fromisoformat(periods[0].start_date),
        allow_unmet_demand=not cfg.require_full_demand_fulfillment,
        default_unmet_penalty_cny_per_unit=None if cfg.require_full_demand_fulfillment else default_penalty,
        solver_preference=cfg.solver_preference,
        time_limit_seconds=cfg.time_limit_seconds,
        integer_shifts=bool(preset["allow_extra_shifts"] and not cfg.allow_relax_integer_shifts),
        allow_extra_shifts=bool(preset["allow_extra_shifts"]),
        allow_overtime=bool(preset["allow_overtime"]),
        allow_subcontract=bool(preset["allow_subcontract"]),
        allow_overflow_warehouse=bool(preset["allow_overflow_warehouse"]),
        allow_spot_transport=bool(preset["allow_spot_transport"]),
        strict_hard_constraints=cfg.strict_hard_constraints,
        frozen_periods=cfg.frozen_months,
        slushy_periods=cfg.slushy_months,
        churn_penalty_cny_per_unit=cfg.churn_penalty_cny_per_unit,
        capacity_adjust_penalty_cny_per_hour=0.0,
        kpi_max_mip_gap=cfg.mip_gap,
        holding_day_count_basis=_HOLDING_DAY_COUNT_BASIS,
        solution_pool_size=1,
        objective_mode="MIN_COST",
    )
    return config, warnings


def _translate_events(
    bundle: CaseBundle,
    months: list[Any],
) -> tuple[tuple[NoOutageWindow, ...], list[str]]:
    """``bundle.events`` → ``no_outage_windows``（未知事件 / 未知对象 fail-closed）。"""
    warnings: list[str] = []
    events = getattr(bundle, "events", None)
    if events is None or events.empty:
        return (), warnings

    for rec in events.to_dict("records"):
        event_type = str(rec.get("event_type") or "")
        if event_type != "FacilityStateChange":
            raise ValueError(
                f"bundle.events 存在未翻译的事件类型 {event_type!r}（2.5c 拍板：未知事件 fail-closed）"
            )
        state = str(rec.get("new_state") or "").lower()
        if "closed" not in state and "open" not in state:
            raise ValueError(
                f"bundle.events 的 FacilityStateChange 状态 {rec.get('new_state')!r} 无法识别"
                "（只支持 closed / open）"
            )

    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    closed_map = extract_closed_intervals_by_object(events, horizon_start, tz)
    if not closed_map:
        return (), warnings

    sup_edges, mfg_edges, _ = _effective_edges(bundle)
    site_types = {str(r["site_id"]): str(r["site_type"]) for _, r in bundle.sites.iterrows()}
    line_factory = {
        str(r["line_id"]): str(r["factory_id"]) for _, r in bundle.production_lines.iterrows()
    }
    line_skus: dict[str, set[str]] = {}
    if not mfg_edges.empty:
        for rec in mfg_edges.to_dict("records"):
            line_skus.setdefault(str(rec["line_id"]), set()).add(str(rec["sku_id"]))

    windows: list[NoOutageWindow] = []
    consumed: set[str] = set()

    # 产线停线：legacy 取「产线自身可用系数」与「所属工厂可用系数」的较小值
    for line_id, factory_id in sorted(line_factory.items()):
        line_blocks = closed_map.get(line_id, [])
        factory_blocks = closed_map.get(factory_id, [])
        consumed.update({line_id, factory_id})
        if not line_blocks and not factory_blocks:
            continue
        if not line_skus.get(line_id):
            raise ValueError(
                f"停线事件无法翻译为 NO LINE 窗口：产线 {line_id} 未登记任何制造边（无产量变量），"
                "NO 的 outage_windows 无法确定折减对象"
                "（2.5c 拍板②：只汇总该产线已登记 SKU，仅当无任何已登记 SKU 时报错）。"
            )
        for month in months:
            factor = min(
                _bucket_availability(line_blocks, month),
                _bucket_availability(factory_blocks, month),
            )
            if factor >= 1.0:
                continue
            windows.append(
                NoOutageWindow(
                    event_id=f"EVT-LINE-{line_id}-{month.period_id}",
                    target_type=OUTAGE_TARGET_LINE,
                    target_id=line_id,
                    period_from=month.period_id,
                    period_to=month.period_id,
                    capacity_factor=factor,
                    reason=f"bundle.events 停线/停产折减（{line_id}，系数 {factor:.4f}）",
                )
            )
        warnings.append(
            f"停线口径：NO 按「产量 ≤ 系数 × 产线紧界」折减（{line_id}），"
            "legacy 按「可用工时 × 系数」折减，多 SKU 产线上两者不等价。"
        )

    # 供应商停供：按供应边折减采购上限
    for rec in sup_edges.to_dict("records") if not sup_edges.empty else []:
        supplier_id = str(rec["supplier_id"])
        blocks = closed_map.get(supplier_id, [])
        if not blocks:
            continue
        consumed.add(supplier_id)
        edge_id = str(rec.get("edge_id") or f"SE_{supplier_id}_{rec['factory_id']}_{rec['raw_sku_id']}")
        for month in months:
            factor = _bucket_availability(blocks, month)
            if factor >= 1.0:
                continue
            windows.append(
                NoOutageWindow(
                    event_id=f"EVT-SUP-{edge_id}-{month.period_id}",
                    target_type=OUTAGE_TARGET_SUPPLIER,
                    target_id=edge_id,
                    period_from=month.period_id,
                    period_to=month.period_id,
                    capacity_factor=factor,
                    reason=f"bundle.events 停供折减（{supplier_id}，系数 {factor:.4f}）",
                )
            )

    # 其余站点（DC / 越库等）关仓：legacy 未建模，NO 按站点出入向流量折减（比 legacy 更严）
    for site_id, site_type in sorted(site_types.items()):
        if site_id in consumed:
            continue
        blocks = closed_map.get(site_id, [])
        if not blocks:
            continue
        consumed.add(site_id)
        for month in months:
            factor = _bucket_availability(blocks, month)
            if factor >= 1.0:
                continue
            windows.append(
                NoOutageWindow(
                    event_id=f"EVT-SITE-{site_id}-{month.period_id}",
                    target_type=OUTAGE_TARGET_SITE,
                    target_id=site_id,
                    period_from=month.period_id,
                    period_to=month.period_id,
                    capacity_factor=factor,
                    reason=f"bundle.events 关仓折减（{site_id}，系数 {factor:.4f}）",
                )
            )
        warnings.append(
            f"关仓口径：站点 {site_id}（{site_type}）的关仓事件已翻译为 NO SITE 窗口"
            "（出入向流量折减），legacy 未建模该事件，适配层比 legacy 更严。"
        )

    unknown = sorted(set(closed_map) - consumed)
    if unknown:
        raise ValueError(
            f"bundle.events 的作用对象 {unknown} 既不是产线、工厂、供应商也不是站点，无法翻译"
            "（2.5c 拍板：未知对象 fail-closed）"
        )
    return tuple(windows), warnings


def _translate_hooks(
    hooks: tuple[Any, ...],
    bundle: CaseBundle,
    fg_skus: list[str],
    supply_edges_frame: pd.DataFrame | None = None,
    no_supply_edges: tuple[NoSupplyEdge, ...] = (),
) -> tuple[tuple[NoBusinessRule, ...], list[str], list[dict[str, Any]]]:
    """已知 hook → NO 声明式规则；未知 hook fail-closed。"""
    warnings: list[str] = []
    applied: list[dict[str, Any]] = []
    rules: list[NoBusinessRule] = []
    dc_ids = [
        str(x)
        for x in bundle.sites.loc[
            bundle.sites["site_type"].isin(["DC", "CROSS_DOCK"]), "site_id"
        ].tolist()
    ]
    for hook in hooks:
        name = type(hook).__name__
        if isinstance(hook, SingleSourceCustomerHook):
            sku_ids = sorted(hook.sku_ids) if hook.sku_ids else list(fg_skus)
            rules.append(
                NoBusinessRule(
                    rule_id=f"SSRC-{name}",
                    rule_type=RULE_TYPE_SINGLE_SOURCE,
                    customer_ids=tuple(dc_ids),
                    sku_ids=tuple(sku_ids),
                    description="legacy SingleSourceCustomerHook：每个 DC 每个 SKU 每期至多一个上游工厂供货",
                )
            )
            applied.append(_applied_hook_entry(hook, name, 1))
            warnings.append(
                "单源口径：NO 的 SINGLE_SOURCE 以 DC 为「客户」约束其入向车道流量，"
                "与 legacy 对干线调拨变量的约束等价；SKU 范围取成品 SKU。"
            )
        elif isinstance(hook, SupplierMoqHook):
            moq_rules = _translate_supplier_moq(supply_edges_frame, no_supply_edges, warnings)
            rules.extend(moq_rules)
            applied.append(_applied_hook_entry(hook, name, len(moq_rules)))
        else:
            raise ValueError(
                f"未知 constraint_hook：{name}（2.5c 拍板：仅翻译 FirmWorkOrderLock / "
                "SupplierMoqHook / SingleSourceCustomerHook，未知 fail-closed）"
            )
    return tuple(rules), warnings, applied


def _applied_hook_entry(hook: Any, type_name: str, no_rules: int) -> dict[str, Any]:
    """legacy 兼容的 ``summary.applied_hooks`` 条目。

    legacy 为 ``{"name": hook.name, **hook.apply()}``（含 ``binary_vars`` / ``constraints`` 计数）；
    NO 侧由声明式规则在编译期展开二元变量与约束，翻译期无法给出这两个计数，
    故以 ``no_rules`` + ``translated_to`` 如实披露（键为增量，不改 ``name``）。
    """
    return {
        "name": getattr(hook, "name", type_name),
        "type": type_name,
        "translated_to": "NO_CUSTOM_CONSTRAINTS",
        "no_rules": no_rules,
    }


def _translate_supplier_moq(
    supply_edges_frame: pd.DataFrame | None,
    no_supply_edges: tuple[NoSupplyEdge, ...],
    warnings: list[str],
) -> list[NoBusinessRule]:
    """``SupplierMoqHook`` → 按供应边逐条的 NO ``MOQ`` 规则（``edge_ids``）。

    legacy 只对 ``min_order_qty > 0`` 的边建约束，且以 ``(供应商, 工厂, 原料)`` 为键（重复行后者覆盖）；
    这里按同一口径逐边生成规则，MOQ 约束的是该边的采购变量（``BUY``）。
    """
    moq_by_key: dict[tuple[str, str, str], float] = {}
    if supply_edges_frame is not None and not supply_edges_frame.empty:
        for rec in supply_edges_frame.to_dict("records"):
            raw = rec.get("min_order_qty")
            moq = 0.0
            if raw is not None and pd.notna(raw):
                moq = float(raw)
            moq_by_key[
                (str(rec["supplier_id"]), str(rec["factory_id"]), str(rec["raw_sku_id"]))
            ] = moq

    grouped: dict[tuple[str, str, str], list[NoSupplyEdge]] = {}
    for edge in no_supply_edges:
        key = (edge.supplier_id, edge.factory_id, str(edge.raw_sku_id))
        grouped.setdefault(key, []).append(edge)

    rules: list[NoBusinessRule] = []
    for key in sorted(grouped):
        moq = float(moq_by_key.get(key, 0.0) or 0.0)
        if moq <= 0.0:
            continue
        edges = grouped[key]
        if len(edges) > 1:
            raise ValueError(
                f"SupplierMoqHook 无法忠实翻译：供应边 {key} 在 NO 侧有 {len(edges)} 条"
                f"（{[edge.edge_id for edge in edges]}），而 legacy 以 (供应商, 工厂, 原料) 为键"
                "只保留一条采购变量；请合并为一条供应边或去掉起订量。"
            )
        edge = edges[0]
        rules.append(
            NoBusinessRule(
                rule_id=f"MOQ-{edge.edge_id}",
                rule_type=RULE_TYPE_MOQ,
                site_ids=(edge.supplier_id,),
                sku_ids=(str(edge.raw_sku_id),),
                min_qty=moq,
                edge_ids=(edge.edge_id,),
                description=(
                    f"legacy SupplierMoqHook：供应边 {edge.edge_id}（{edge.supplier_id}→"
                    f"{edge.factory_id}，{edge.raw_sku_id}）每期采购要么为 0，要么不低于 {moq:,.0f} 件"
                ),
            )
        )

    if not rules:
        warnings.append(
            "采购起订量口径：bundle 中没有任何 min_order_qty > 0 的供应边，"
            "本轮未加起订量约束（与 legacy SupplierMoqHook 行为一致）。"
        )
    else:
        warnings.append(
            f"采购起订量口径：按供应边逐条翻译为 NO 的 MOQ 规则（{len(rules)} 条，edge_ids 作用域），"
            "与 legacy SupplierMoqHook 的逐边口径一致；联动上界取 NO 紧界"
            "（该原料需求上界与供应边期间上限取小），legacy 取「月供应能力×桶系数」或 max(1e6, 起订量×20)。"
        )
    return rules


def _expand_firm_orders(
    cfg: SopRunConfig, buckets_by_month: dict[str, tuple[NoPeriod, ...]] | None
) -> list[dict[str, Any]]:
    """锁定工单 → NO ``firm_work_orders`` 行。

    月桶下逐单一行；hybrid 下按 legacy 口径把月量拆到该月各桶（``firm_qty × 桶 capacity_scale``），
    期间不在规划期内时显式失败。
    """
    rows: list[dict[str, Any]] = []
    for order in cfg.firm_work_orders:
        period_id = str(order.period_id)
        if buckets_by_month is None:
            rows.append(
                {
                    "line_id": str(order.line_id),
                    "sku_id": str(order.sku_id),
                    "period_id": period_id,
                    "firm_qty": float(order.firm_qty),
                    "hard_lock": bool(order.hard_lock),
                }
            )
            continue
        buckets = buckets_by_month.get(period_id)
        if buckets is None:
            raise ValueError(
                f"锁定工单的期间 {period_id} 不在规划期内，无法展开到周桶（hybrid fail-closed）"
            )
        for bucket in buckets:
            rows.append(
                {
                    "line_id": str(order.line_id),
                    "sku_id": str(order.sku_id),
                    "period_id": bucket.label,
                    "firm_qty": float(order.firm_qty) * float(bucket.capacity_scale),
                    "hard_lock": bool(order.hard_lock),
                }
            )
    return rows


def _expand_shift_tiers(
    tiers: pd.DataFrame, buckets_by_month: dict[str, tuple[NoPeriod, ...]] | None
) -> pd.DataFrame:
    """班次分档：hybrid 下把「按月期间专属行」展开到该月各周桶标签（legacy 按 ``month_id`` 取系数）。"""
    if buckets_by_month is None or tiers.empty:
        return tiers
    rows: list[dict[str, Any]] = []
    for rec in tiers.to_dict("records"):
        period_id = str(rec.get("period_id", "") or "").strip()
        if period_id in ("", "DEFAULT"):
            rows.append(dict(rec))
            continue
        buckets = buckets_by_month.get(period_id)
        if buckets is None:
            raise ValueError(
                f"production_shift_tiers 的期间 {period_id} 不在规划期内，无法展开到周桶"
            )
        for bucket in buckets:
            row = dict(rec)
            row["period_id"] = bucket.label
            rows.append(row)
    return pd.DataFrame(rows)


def _build_view(
    bundle: CaseBundle,
    pkg: SopDataPackage,
    cfg: SopRunConfig,
    demand_orders: pd.DataFrame,
    buckets_by_month: dict[str, tuple[NoPeriod, ...]] | None = None,
) -> dict[str, Any]:
    """组装 NO 编译器读取的表名字典。"""
    sup_edges, mfg_edges, dist_edges = _effective_edges(bundle)
    firm_rows = _expand_firm_orders(cfg, buckets_by_month)
    baseline: dict[str, Any] | None = None
    if cfg.previous_plan_baseline is not None:
        baseline = {
            "plan_id": str(cfg.previous_plan_baseline.plan_id),
            "production_qty": dict(cfg.previous_plan_baseline.production_qty),
            "trunk_shipment_qty": dict(cfg.previous_plan_baseline.trunk_shipment_qty),
        }
    return {
        "sites": bundle.sites,
        "products": bundle.products,
        "bom": bundle.bom,
        "transport_lanes": bundle.transport_lanes,
        "inventory_policies": bundle.inventory_policies,
        "demand_orders": demand_orders,
        "production_lines": bundle.production_lines,
        "manufacturing_edges": mfg_edges,
        "supply_edges": sup_edges,
        "distribution_edges": dist_edges,
        "warehouse_capacities": pkg.warehouse_capacities,
        "production_shift_tiers": _expand_shift_tiers(pkg.production_shift_tiers, buckets_by_month),
        "transport_capacity_pools": pkg.transport_capacity_pools,
        "firm_work_orders": firm_rows,
        "previous_plan_baseline": baseline,
    }


# ---------------------------------------------------------------------------
# 结果翻译：NO 结果表 → legacy 六张台账
# ---------------------------------------------------------------------------


def _period_scales(model_input: NoModelInput, config: NoRunConfig) -> dict[str, float]:
    return {
        period.label: period_capacity_scale(period, float(config.period_days))
        for period in model_input.periods
    }


# ---------------------------------------------------------------------------
# 混合桶月度归集（2.5c 拍板⑤）
# ---------------------------------------------------------------------------

#: 表名 → 归集规则。键：``sum`` 求和 / ``max`` 取最大 / ``first`` 取首桶 / ``last`` 取末桶 /
#: ``scaled_sum`` 乘桶 capacity_scale 后求和 / ``ratio`` 由 (cost, qty) 重算 / ``utilization`` 重算。
_ROLLUP_SPECS: dict[str, dict[str, tuple[str, ...]]] = {
    "production": {"sum": ("qty", "hours", "cost_cny"), "ratio": ("unit_cost_cny",)},
    "purchase": {"sum": ("qty", "cost_cny"), "ratio": ("unit_cost_cny",)},
    "direct_supply_procurement": {"sum": ("qty", "cost_cny"), "ratio": ("unit_cost_cny",)},
    "subcontract": {"sum": ("qty", "cost_cny"), "ratio": ("unit_cost_cny",)},
    "supply": {"sum": ("qty",)},
    "demand": {
        "sum": ("demand_qty", "delivered_qty", "unmet_qty", "penalty_cost_cny"),
        "first": ("penalty_cny_per_unit",),
    },
    "inventory": {
        "sum": ("holding_cost_cny",),
        "first": ("beginning_qty", "holding_cost_cny_per_unit"),
        "last": ("ending_qty",),
    },
    "flows": {"sum": ("qty", "cost_cny"), "ratio": ("unit_cost_cny",)},
    "production_load": {
        "sum": ("base_cap_hours", "effective_total_cap_hours", "used_hours", "overtime_hours"),
        "scaled_sum": ("extra_shifts",),
        "utilization": ("utilization_ratio",),
    },
    "warehouse_load": {
        "sum": ("inbound_pallets", "outbound_pallets", "inbound_cost_cny", "outbound_cost_cny"),
        "max": ("peak_pallets",),
        "scaled_sum": ("overflow_pallets",),
        "first": ("own_cap_pallets", "peak_factor"),
    },
    "transport_load": {
        "sum": (
            "required_pallets",
            "contract_pallets",
            "spot_pallets",
            "contract_cost_cny",
            "spot_cost_cny",
        )
    },
}

#: relaxations 按 kind 分别归集：库容打穿取 max，其余（罚金类）求和
_RELAXATION_MAX_KINDS: tuple[str, ...] = ("WSLK",)


def _rollup_frame(
    name: str,
    frame: pd.DataFrame,
    bucket_month: dict[str, str],
    bucket_order: dict[str, int],
    scales: dict[str, float],
    warnings: list[str],
) -> pd.DataFrame:
    """把一张 NO 结果表按「桶 → 月」归集（规则见 ``_ROLLUP_SPECS``）。"""
    if frame.empty or "period" not in frame.columns:
        return frame
    spec = _ROLLUP_SPECS.get(name)
    if name == "relaxations":
        value_cols: set[str] = {"qty"}
        key_cols = [col for col in ("kind", "key") if col in frame.columns]
        spec = {}
    else:
        if spec is None:
            warnings.append(
                f"月度归集：结果表 {name} 未登记归集规则，按「数值列求和、其余取首桶」通用规则处理。"
            )
            spec = {}
        value_cols = set()
        for rule_cols in spec.values():
            value_cols.update(rule_cols)
        key_cols = [col for col in frame.columns if col != "period" and col not in value_cols]

    def _num(value: Any) -> float:
        return float(value or 0.0)

    records = frame.to_dict("records")
    records.sort(key=lambda rec: bucket_order.get(str(rec["period"]), 0))

    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    order: list[tuple[Any, ...]] = []
    for rec in records:
        label = str(rec["period"])
        month = bucket_month.get(label)
        if month is None:
            raise ValueError(f"结果表 {name} 的期间 {label} 不在桶→月映射中，无法归集")
        key = (month, *(str(rec[col]) for col in key_cols))
        bucket = groups.get(key)
        if bucket is None:
            bucket = {
                "month": month,
                "identity": {col: rec[col] for col in key_cols},
                "kind": str(rec.get("kind")) if name == "relaxations" else None,
                "values": {},
                "first": {},
                "last": {},
            }
            groups[key] = bucket
            order.append(key)
        values = bucket["values"]
        for col in spec.get("sum", ()):
            values[col] = values.get(col, 0.0) + _num(rec.get(col))
        for col in spec.get("scaled_sum", ()):
            values[col] = values.get(col, 0.0) + _num(rec.get(col)) * scales.get(label, 1.0)
        for col in spec.get("max", ()):
            values[col] = max(values.get(col, 0.0), _num(rec.get(col)))
        for col in spec.get("first", ()):
            bucket["first"].setdefault(col, rec.get(col))
        for col in spec.get("last", ()):
            bucket["last"][col] = rec.get(col)
        if name == "relaxations":
            col = "qty"
            current = values.get(col, 0.0)
            values[col] = (
                max(current, _num(rec.get(col)))
                if bucket["kind"] in _RELAXATION_MAX_KINDS
                else current + _num(rec.get(col))
            )
        if not spec and name != "relaxations":
            for col in frame.columns:
                if col == "period" or col in key_cols:
                    continue
                if pd.api.types.is_number(rec.get(col)):
                    values[col] = values.get(col, 0.0) + _num(rec.get(col))
                else:
                    bucket["first"].setdefault(col, rec.get(col))

    rows: list[dict[str, Any]] = []
    for key in order:
        bucket = groups[key]
        row: dict[str, Any] = dict(bucket["identity"])
        row["period"] = bucket["month"]
        row.update(bucket["values"])
        for col, value in bucket["first"].items():
            row[col] = value
        for col, value in bucket["last"].items():
            row[col] = value
        for col in spec.get("ratio", ()):
            qty = _num(row.get("qty"))
            cost = _num(row.get("cost_cny"))
            row[col] = cost / qty if qty > 0 else _num(bucket["first"].get(col))
        for col in spec.get("utilization", ()):
            base = _num(row.get("base_cap_hours"))
            row[col] = _num(row.get("used_hours")) / base if base > 0 else 0.0
        rows.append(row)
    return pd.DataFrame(rows)


def _rollup_result_to_months(
    result: NoPlanResult,
    model_input: NoModelInput,
    bucket_month: dict[str, str],
) -> tuple[NoPlanResult, list[str]]:
    """把 NO 结果表按「桶 → 月」归集，供既有六张台账构造器按月标签读取。"""
    warnings: list[str] = []
    scales = _period_scales(model_input, result.config)
    bucket_order = {period.label: period.index for period in model_input.periods}
    tables: dict[str, pd.DataFrame] = {}
    for name, frame in result.tables.items():
        if not isinstance(frame, pd.DataFrame):
            tables[name] = frame
            continue
        tables[name] = _rollup_frame(name, frame, bucket_month, bucket_order, scales, warnings)
    return replace(result, tables=tables), warnings


def _build_weekly_bucket_detail(
    result: NoPlanResult,
    model_input: NoModelInput,
    bucket_month: dict[str, str],
) -> list[dict[str, Any]]:
    """周桶明细（拍板⑤：保留周桶明细，作为 ``summary`` 增量键）。"""
    demand = _table(result, "demand")
    production = _table(result, "production")
    purchase = _table(result, "purchase")
    direct_supply = _table(result, "direct_supply_procurement")
    inventory = _table(result, "inventory")
    transport = _table(result, "transport_load")

    def _by(frame: pd.DataFrame, col: str) -> dict[str, float]:
        return _sum_by(frame, col)

    demand_qty = _by(demand, "demand_qty")
    delivered = _by(demand, "delivered_qty")
    unmet = _by(demand, "unmet_qty")
    production_qty = _by(production, "qty")
    manufacturing_cost = _by(production, "cost_cny")
    procurement_cost = _by(purchase, "cost_cny")
    # 2.5c-S5：供应商起点直供弧的采购成本并入周桶采购口径
    direct_procurement_cost = _by(direct_supply, "cost_cny")
    holding_cost = _by(inventory, "holding_cost_cny")
    contract_cost = _by(transport, "contract_cost_cny")
    spot_cost = _by(transport, "spot_cost_cny")

    rows: list[dict[str, Any]] = []
    for period in model_input.periods:
        if period.bucket_type != BUCKET_TYPE_WEEK:
            continue
        label = period.label
        rows.append(
            {
                "period_label": label,
                "month_id": bucket_month.get(label, label),
                "start_date": period.start_date,
                "end_date": period.end_date,
                "days": period_days_of(period),
                "capacity_scale": round(
                    period_capacity_scale(period, float(result.config.period_days)), 6
                ),
                "demand_qty": round(demand_qty.get(label, 0.0), 4),
                "delivered_qty": round(delivered.get(label, 0.0), 4),
                "unmet_qty": round(unmet.get(label, 0.0), 4),
                "production_qty": round(production_qty.get(label, 0.0), 4),
                "procurement_cost_cny": round(
                    procurement_cost.get(label, 0.0) + direct_procurement_cost.get(label, 0.0), 4
                ),
                "manufacturing_cost_cny": round(manufacturing_cost.get(label, 0.0), 4),
                "holding_cost_cny": round(holding_cost.get(label, 0.0), 4),
                "transport_cost_cny": round(
                    contract_cost.get(label, 0.0) + spot_cost.get(label, 0.0), 4
                ),
            }
        )
    return rows


def _build_production_load_df(
    result: NoPlanResult,
    model_input: NoModelInput,
    months: list[Any],
) -> pd.DataFrame:
    load = _table(result, "production_load")
    subcontract = _table(result, "subcontract")
    lines_by_factory: dict[str, list[str]] = {}
    for line in model_input.lines:
        lines_by_factory.setdefault(line.factory_id, []).append(line.line_id)

    sub_by_factory_period: dict[tuple[str, str], float] = {}
    if not subcontract.empty:
        for rec in subcontract.to_dict("records"):
            key = (str(rec["factory_id"]), str(rec["period"]))
            sub_by_factory_period[key] = sub_by_factory_period.get(key, 0.0) + float(rec["qty"])

    rows: list[dict[str, Any]] = []
    for rec in load.to_dict("records"):
        factory_id = str(rec["factory_id"])
        line_id = str(rec["line_id"])
        period_id = str(rec["period"])
        line_count = max(1, len(lines_by_factory.get(factory_id, [])))
        sub_qty = sub_by_factory_period.get((factory_id, period_id), 0.0) / line_count
        extra_shifts = float(rec["extra_shifts"])
        overtime = float(rec["overtime_hours"])
        utilization = float(rec["utilization_ratio"])
        rows.append(
            {
                "factory_id": factory_id,
                "line_id": line_id,
                "period_id": period_id,
                "base_cap_hours": round(float(rec["base_cap_hours"]), 2),
                "effective_total_cap_hours": round(float(rec["effective_total_cap_hours"]), 2),
                "used_hours": round(float(rec["used_hours"]), 2),
                "extra_shifts": round(extra_shifts, 2),
                "overtime_hours": round(overtime, 2),
                "subcontract_qty": round(sub_qty, 2),
                "utilization_ratio": round(utilization, 4),
                "status_level": _classify_load_level(
                    utilization,
                    overflow_used=(extra_shifts > 0.01 or overtime > 0.1 or sub_qty > 0.1),
                ),
            }
        )
    frame = pd.DataFrame(rows)
    if not frame.empty:
        order = {month.period_id: index for index, month in enumerate(months)}
        frame = frame.sort_values(
            by=["factory_id", "line_id", "period_id"],
            key=lambda col: col.map(order) if col.name == "period_id" else col,
        ).reset_index(drop=True)
    return frame


def _build_warehouse_load_df(
    result: NoPlanResult,
    model_input: NoModelInput,
    bundle: CaseBundle,
    months: list[Any],
) -> tuple[pd.DataFrame, list[str]]:
    warnings: list[str] = []
    load = _table(result, "warehouse_load")
    relaxations = _table(result, "relaxations")
    site_types = {str(r["site_id"]): str(r["site_type"]) for _, r in bundle.sites.iterrows()}
    warehouses = {wh.site_id: wh for wh in model_input.warehouses}
    sites = [
        str(x)
        for x in bundle.sites.loc[
            bundle.sites["site_type"].isin(["FACTORY", "DC", "CROSS_DOCK"]), "site_id"
        ].tolist()
    ]

    load_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    if not load.empty:
        for rec in load.to_dict("records"):
            load_by_key[(str(rec["site_id"]), str(rec["period"]))] = rec

    slack_by_key: dict[tuple[str, str], float] = {}
    if not relaxations.empty:
        for rec in relaxations.to_dict("records"):
            if str(rec.get("kind")) != "WSLK":
                continue
            key = (str(rec["key"]), str(rec["period"]))
            slack_by_key[key] = max(slack_by_key.get(key, 0.0), float(rec["qty"]))

    rows: list[dict[str, Any]] = []
    for site_id in sites:
        wh = warehouses.get(site_id)
        if wh is None:
            warnings.append(
                f"站点 {site_id} 在 warehouse_capacities 中无记录：NO 不施加库容约束，"
                "本行按 legacy 默认值（2000 托 / 峰值系数 1.15 / 吞吐 3000 托）占位，流量取 0。"
            )
            own_cap = 2000.0
            in_cap = out_cap = 3000.0
        else:
            own_cap = max(1e-6, float(wh.max_storage_pallets))
            in_cap = max(1e-6, float(wh.max_inbound_pallets))
            out_cap = max(1e-6, float(wh.max_outbound_pallets))
        for month in months:
            rec = load_by_key.get((site_id, month.period_id), {})
            peak_stored = float(rec.get("peak_pallets", 0.0))
            overflow = float(rec.get("overflow_pallets", 0.0))
            in_pallets = float(rec.get("inbound_pallets", 0.0))
            out_pallets = float(rec.get("outbound_pallets", 0.0))
            slack = slack_by_key.get((site_id, month.period_id), 0.0)
            sto_util = round(peak_stored / own_cap, 4)
            in_util = round(in_pallets / in_cap, 4)
            out_util = round(out_pallets / out_cap, 4)
            rows.append(
                {
                    "site_id": site_id,
                    "site_type": site_types.get(site_id, "DC"),
                    "period_id": month.period_id,
                    "own_capacity_pallets": round(own_cap, 1),
                    "peak_stored_pallets": round(peak_stored, 2),
                    "overflow_rented_pallets": round(overflow, 2),
                    "storage_utilization_ratio": sto_util,
                    "inbound_pallets": round(in_pallets, 2),
                    "outbound_pallets": round(out_pallets, 2),
                    "inbound_utilization_ratio": in_util,
                    "outbound_utilization_ratio": out_util,
                    "status_level": _classify_load_level(
                        max(sto_util, in_util, out_util),
                        overflow_used=(overflow > 0.1 or slack > 0.1),
                    ),
                }
            )
    return pd.DataFrame(rows), warnings


def _build_transport_load_df(
    result: NoPlanResult,
    model_input: NoModelInput,
    months: list[Any],
) -> tuple[pd.DataFrame, list[str]]:
    warnings: list[str] = []
    load = _table(result, "transport_load")
    load_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    if not load.empty:
        for rec in load.to_dict("records"):
            load_by_key[(str(rec["pool_id"]), str(rec["period"]))] = rec

    rows: list[dict[str, Any]] = []
    for pool in model_input.transport_pools:
        cap = max(1e-6, float(pool.contract_capacity_pallets))
        for month in months:
            rec = load_by_key.get((pool.pool_id, month.period_id))
            if rec is None:
                warnings.append(
                    f"运力池 {pool.pool_id} 在 {month.period_id} 无 NO 负载行（该池未覆盖任何保留车道），"
                    "本行按 0 流量占位以保持台账形状。"
                )
                contract_used = spot_used = 0.0
            else:
                contract_used = float(rec["contract_pallets"])
                spot_used = float(rec["spot_pallets"])
            utilization = round((contract_used + spot_used) / cap, 4)
            rows.append(
                {
                    "pool_id": pool.pool_id,
                    "scope": pool.scope,
                    "origin_site_id": pool.origin_site_id,
                    "dest_site_or_region": pool.dest_site_or_region,
                    "period_id": month.period_id,
                    "contract_cap_pallets": round(cap, 1),
                    "contract_used_pallets": round(contract_used, 2),
                    "spot_used_pallets": round(spot_used, 2),
                    "utilization_ratio": utilization,
                    "status_level": _classify_load_level(utilization, overflow_used=(spot_used > 0.1)),
                }
            )
    return pd.DataFrame(rows), warnings


def _build_monthly_pnl_df(
    result: NoPlanResult,
    model_input: NoModelInput,
    months: list[Any],
    sku_price: dict[str, float],
    sku_val: dict[str, float],
    fg_skus: list[str],
    rm_skus: list[str],
) -> tuple[pd.DataFrame, dict[str, float], list[str]]:
    """月度 P&L：8 个 legacy 成本项按期归集 + 收入 / 营运资本派生。"""
    warnings: list[str] = []
    scales = _period_scales(model_input, result.config)
    lines = {line.line_id: line for line in model_input.lines}
    warehouses = {wh.site_id: wh for wh in model_input.warehouses}

    demand = _table(result, "demand")
    purchase = _table(result, "purchase")
    direct_supply = _table(result, "direct_supply_procurement")
    production = _table(result, "production")
    subcontract = _table(result, "subcontract")
    inventory = _table(result, "inventory")
    wh_load = _table(result, "warehouse_load")
    tr_load = _table(result, "transport_load")
    prod_load = _table(result, "production_load")

    demand_qty = _sum_by(demand, "demand_qty")
    delivered_qty = _sum_by(demand, "delivered_qty")
    unmet_qty = _sum_by(demand, "unmet_qty")
    procurement = _sum_by(purchase, "cost_cny")
    # 2.5c-S5：供应商起点直供弧的采购成本独立归集，与 L1 供应边采购成本同科目合计
    direct_procurement = _sum_by(direct_supply, "cost_cny")
    manufacturing = _sum_by(production, "cost_cny")
    subcontract_cost = _sum_by(subcontract, "cost_cny")
    holding = _sum_by(inventory, "holding_cost_cny")
    inbound_cost = _sum_by(wh_load, "inbound_cost_cny")
    outbound_cost = _sum_by(wh_load, "outbound_cost_cny")
    contract_cost = _sum_by(tr_load, "contract_cost_cny")
    spot_cost = _sum_by(tr_load, "spot_cost_cny")

    # N1：增班 / 加班 / 溢流仓按 IR 单价逐期精算
    flex_by_period: dict[str, float] = {}
    if not prod_load.empty:
        for rec in prod_load.to_dict("records"):
            line = lines.get(str(rec["line_id"]))
            if line is None:
                continue
            label = str(rec["period"])
            scale = scales.get(label, 1.0)
            flex_by_period[label] = flex_by_period.get(label, 0.0) + float(rec["extra_shifts"]) * float(
                line.extra_shift_fixed_cost_cny
            ) * scale + float(rec["overtime_hours"]) * float(line.overtime_cost_cny_per_hour)

    rent_by_period: dict[str, float] = {}
    if not wh_load.empty:
        for rec in wh_load.to_dict("records"):
            wh = warehouses.get(str(rec["site_id"]))
            if wh is None:
                continue
            label = str(rec["period"])
            rent_by_period[label] = rent_by_period.get(label, 0.0) + float(
                rec["overflow_pallets"]
            ) * float(wh.overflow_cost_cny_per_pallet) * scales.get(label, 1.0)

    # 收入：交付量 × 需求计划单价（legacy 口径，NO 的 MIN_COST 目标不含收入）
    revenue_by_period: dict[str, float] = {}
    if not demand.empty:
        for rec in demand.to_dict("records"):
            label = str(rec["period"])
            sku = str(rec["sku_id"])
            revenue_by_period[label] = revenue_by_period.get(label, 0.0) + float(
                rec["delivered_qty"]
            ) * float(sku_price.get(sku, 150.0))

    # 月末库存占用资金
    inventory_value: dict[str, float] = {}
    if not inventory.empty:
        for rec in inventory.to_dict("records"):
            label = str(rec["period"])
            sku = str(rec["sku_id"])
            default_value = 20.0 if sku in rm_skus else 100.0
            inventory_value[label] = inventory_value.get(label, 0.0) + float(
                rec["ending_qty"]
            ) * float(sku_val.get(sku, default_value))

    rows: list[dict[str, Any]] = []
    totals = dict.fromkeys(_LEGACY_COST_KEYS, 0.0)
    peak_wc = 0.0
    for month in months:
        label = month.period_id
        dem = demand_qty.get(label, 0.0)
        dele = delivered_qty.get(label, 0.0)
        short = unmet_qty.get(label, 0.0)
        revenue = revenue_by_period.get(label, 0.0)
        flex = flex_by_period.get(label, 0.0)
        sub = subcontract_cost.get(label, 0.0)
        hold = holding.get(label, 0.0) + inbound_cost.get(label, 0.0) + outbound_cost.get(label, 0.0)
        rent = rent_by_period.get(label, 0.0)
        tr_con = contract_cost.get(label, 0.0)
        tr_spot = spot_cost.get(label, 0.0)
        proc = procurement.get(label, 0.0) + direct_procurement.get(label, 0.0)
        mfg = manufacturing.get(label, 0.0)
        total_cost = proc + mfg + flex + sub + hold + rent + tr_con + tr_spot
        end_inv = inventory_value.get(label, 0.0)
        peak_wc = max(peak_wc, end_inv)
        rows.append(
            {
                "period_id": label,
                "demand_qty": round(dem, 2),
                "delivered_qty": round(dele, 2),
                "shortage_qty": round(short, 2),
                "fill_rate": round(dele / max(1e-6, dem), 4),
                "revenue_cny": round(revenue, 2),
                "total_cost_cny": round(total_cost, 2),
                "gross_margin_cny": round(revenue - total_cost, 2),
                "working_capital_cny": round(end_inv, 2),
                "overflow_rent_cny": round(rent, 2),
                "flex_mfg_cny": round(flex + sub, 2),
                "spot_transport_cny": round(tr_spot, 2),
            }
        )
        totals["procurement_cost_cny"] += proc
        totals["manufacturing_cost_cny"] += mfg
        totals["extra_shift_and_overtime_cny"] += flex
        totals["subcontract_cost_cny"] += sub
        totals["holding_and_handling_cny"] += hold
        totals["overflow_warehouse_rent_cny"] += rent
        totals["contract_transport_cny"] += tr_con
        totals["spot_transport_cny"] += tr_spot

    warnings.append(
        "成本口径：月度 total_cost_cny 只含 legacy 的 8 个经营成本项；NO 独有的运输成本、缺货惩罚与"
        "非经营罚金不在其中（见 cost_breakdown_cny 的 lane_transport_cny / shortage_penalty_cny / "
        "unallocated_penalty_cny）。"
    )
    warnings.append(
        "收入口径：revenue_cny 由交付量 × 需求计划单价派生（NO 目标为 MIN_COST，不含收入项）。"
    )
    return pd.DataFrame(rows), {**totals, "peak_working_capital_cny": peak_wc}, warnings


def _build_plan_production_df(
    result: NoPlanResult,
    bundle: CaseBundle,
    cfg: SopRunConfig,
    months: list[Any],
) -> pd.DataFrame:
    production = _table(result, "production")
    qty_by_key: dict[tuple[str, str, str], float] = {}
    if not production.empty:
        for rec in production.to_dict("records"):
            key = (str(rec["line_id"]), str(rec["sku_id"]), str(rec["period"]))
            qty_by_key[key] = qty_by_key.get(key, 0.0) + float(rec["qty"])

    firm_by_key: dict[tuple[str, str, str], float] = {}
    for order in cfg.firm_work_orders:
        key = (str(order.line_id), str(order.sku_id), str(order.period_id))
        firm_by_key[key] = firm_by_key.get(key, 0.0) + float(order.firm_qty)

    prev_base = cfg.previous_plan_baseline
    line_factory = {
        str(r["line_id"]): str(r["factory_id"]) for _, r in bundle.production_lines.iterrows()
    }
    _, mfg_edges, _ = _effective_edges(bundle)
    line_skus: dict[str, list[str]] = {}
    if not mfg_edges.empty:
        for rec in mfg_edges.to_dict("records"):
            line_skus.setdefault(str(rec["line_id"]), []).append(str(rec["sku_id"]))

    rows: list[dict[str, Any]] = []
    for line_id, factory_id in line_factory.items():
        for month in months:
            is_frozen = bool(prev_base is not None and month.month_index < cfg.frozen_months)
            for sku in sorted(set(line_skus.get(line_id, []))):
                qty = qty_by_key.get((line_id, sku, month.period_id), 0.0)
                prev_qty = (
                    float(prev_base.production_qty.get(f"{line_id}|{sku}|{month.month_id}", 0.0))
                    if prev_base
                    else 0.0
                )
                delta = qty - prev_qty if prev_base else 0.0
                rows.append(
                    {
                        "period_id": month.month_id,
                        "factory_id": factory_id,
                        "line_id": line_id,
                        "sku_id": sku,
                        "planned_qty": round(qty, 2),
                        "prev_planned_qty": round(prev_qty, 2),
                        "firm_locked_qty": round(
                            firm_by_key.get((line_id, sku, month.month_id), 0.0), 2
                        ),
                        "is_frozen": is_frozen,
                        "delta_vs_prev": round(delta, 2),
                    }
                )
    return pd.DataFrame(rows)


def _dist_channel_context(
    bundle: CaseBundle,
    fg_skus: list[str],
    rm_skus: list[str],
) -> tuple[list[str], list[str], list[str], dict[str, set[str]], set[str], list[str], pd.DataFrame]:
    """分销通道上下文：``(工厂, 供应商, DC/越库, 工厂可产 SKU, 成品集合, 非原料成品, 分销边表)``。"""
    site_types = {str(r["site_id"]): str(r["site_type"]) for _, r in bundle.sites.iterrows()}
    fac_ids = [site for site, kind in site_types.items() if kind == "FACTORY"]
    sup_ids = [site for site, kind in site_types.items() if kind == "SUPPLIER"]
    dc_ids = [site for site, kind in site_types.items() if kind in ("DC", "CROSS_DOCK")]
    fac_compat: dict[str, set[str]] = {fid: set() for fid in fac_ids}
    _, mfg_edges, dist = _effective_edges(bundle)
    if not mfg_edges.empty:
        for rec in mfg_edges.to_dict("records"):
            fid = str(rec["factory_id"])
            if fid in fac_compat:
                fac_compat[fid].add(str(rec["sku_id"]))
    fg_set = set(fg_skus)
    rm_set = set(rm_skus)
    non_rm_fg = [sku for sku in fg_skus if sku not in rm_set] or list(fg_skus)
    return fac_ids, sup_ids, dc_ids, fac_compat, fg_set, non_rm_fg, dist


def _expand_dist_record(
    rec: dict[str, Any],
    dc_ids: list[str],
    fac_compat: dict[str, set[str]],
    sup_ids: list[str],
    fg_set: set[str],
    non_rm_fg: list[str],
) -> tuple[str, str, list[str]] | None:
    """把一条 ``distribution_edges`` 记录展开为 ``(起点, 终点, SKU 列表)``；不合法时返回 ``None``。

    规则与 ``planner.py`` 一致：终点必须是 DC/越库，起点必须是工厂或供应商；
    ``sku_id == "*"`` 时工厂展开为其可产 SKU、供应商展开为非原料成品；显式 SKU 必须落在
    工厂可产集合（工厂起点）或成品集合（供应商起点）内。
    """
    orig = str(rec["origin_site_id"])
    dest = str(rec["dest_site_id"])
    if dest not in dc_ids or (orig not in fac_compat and orig not in sup_ids):
        return None
    raw_sku = str(rec["sku_id"])
    if orig in fac_compat:
        expanded = (
            sorted(fac_compat[orig])
            if raw_sku == "*"
            else ([raw_sku] if raw_sku in fac_compat[orig] else [])
        )
    else:
        expanded = list(non_rm_fg) if raw_sku == "*" else ([raw_sku] if raw_sku in fg_set else [])
    return orig, dest, expanded


def _allowed_trunk_skus(
    bundle: CaseBundle,
    fg_skus: list[str],
    rm_skus: list[str],
) -> dict[tuple[str, str], set[str]]:
    """复刻 legacy ``allowed_trunk_skus``：按 ``distribution_edges`` 展开可调拨 (起点, 终点, SKU)。

    ``distribution_edges`` 为空时回退为「工厂→各 DC 全可产 SKU」。
    """
    fac_ids, sup_ids, dc_ids, fac_compat, fg_set, non_rm_fg, dist = _dist_channel_context(
        bundle, fg_skus, rm_skus
    )
    allowed: dict[tuple[str, str], set[str]] = {}
    if not dist.empty:
        for rec in dist.to_dict("records"):
            expanded = _expand_dist_record(rec, dc_ids, fac_compat, sup_ids, fg_set, non_rm_fg)
            if expanded is None:
                continue
            orig, dest, skus = expanded
            for sku in skus:
                allowed.setdefault((orig, dest), set()).add(sku)
    else:
        for fid in fac_ids:
            for did in dc_ids:
                if fac_compat.get(fid):
                    allowed[(fid, did)] = set(fac_compat[fid])
        if not fac_ids:
            for sid in sup_ids:
                for did in dc_ids:
                    allowed[(sid, did)] = set(fg_skus)
    return allowed


def _opt_float(value: Any) -> float | None:
    """与 legacy ``_clean_opt_float`` 一致：空值 / NaN → ``None``。"""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if pd.notna(number) else None


def _lane_sku_scope(
    bundle: CaseBundle,
    model_input: NoModelInput,
    fg_skus: list[str],
    rm_skus: list[str],
) -> tuple[dict[str, tuple[str, ...]], list[str]]:
    """按 legacy 合法通道确定每条车道允许承运的 SKU（2.5c 稀疏化，2.5c-S3 拍板 B+C）。

    * 供应商→工厂入厂车道：只挂 ``supply_edges`` 中该 (供应商, 工厂) 合法供应的原料；
    * 工厂/供应商→DC 干线：只挂 ``_allowed_trunk_skus`` 展开的合法成品；
    * 终到需求站点的末端车道：只挂该站点有需求的 SKU；
    * 上期基线发运（``previous_baseline.shipment_qty``）涉及的 (起点, 终点, SKU) 一律保留，
      避免冻结区基线因通道收窄而失去流量变量；
    * 未识别通道（既非上述三类、也非基线通道）保持全量，并在 warnings 中显式披露，不静默收窄。
    """
    warnings: list[str] = []
    allowed = _allowed_trunk_skus(bundle, fg_skus, rm_skus)
    supply_channels: dict[tuple[str, str], set[str]] = {}
    for edge in model_input.supply_edges:
        supply_channels.setdefault((edge.supplier_id, edge.factory_id), set()).add(edge.raw_sku_id)
    demand_skus: dict[str, set[str]] = {}
    for demand in model_input.demands:
        demand_skus.setdefault(demand.customer_id, set()).add(demand.sku_id)
    baseline_channels: dict[tuple[str, str], set[str]] = {}
    if model_input.previous_baseline is not None:
        for raw_key, _qty in model_input.previous_baseline.shipment_qty:
            parts = raw_key.split("|")
            if len(parts) == 4:
                baseline_channels.setdefault((parts[0], parts[1]), set()).add(parts[2])

    scope: dict[str, tuple[str, ...]] = {}
    dense_lanes: list[str] = []
    widened_lanes: list[str] = []
    for arc in model_input.arcs:
        key = (arc.origin, arc.dest)
        if key in allowed:
            legal = set(allowed[key])
        elif arc.dest in demand_skus:
            legal = set(demand_skus[arc.dest])
        elif key in supply_channels:
            legal = set(supply_channels[key])
        else:
            dense_lanes.append(arc.lane_id)
            continue
        extra = baseline_channels.get(key)
        if extra:
            legal |= extra
            widened_lanes.append(arc.lane_id)
        registered = [sku for sku, _ in arc.unit_costs if sku in legal]
        if not registered:
            dense_lanes.append(arc.lane_id)
            continue
        scope[arc.lane_id] = tuple(registered)

    if dense_lanes:
        warnings.append(
            f"车道稀疏化：{len(dense_lanes)} 条车道未匹配到合法通道（供应商入厂 / 干线 / 末端 / 上期基线），"
            f"保持全量 SKU 口径：{', '.join(sorted(dense_lanes)[:10])}"
            f"{' …' if len(dense_lanes) > 10 else ''}。"
        )
    if widened_lanes:
        warnings.append(
            f"车道稀疏化：{len(widened_lanes)} 条车道按上期基线发运补挂了合法通道之外的 SKU："
            f"{', '.join(sorted(set(widened_lanes))[:10])}"
            f"{' …' if len(set(widened_lanes)) > 10 else ''}。"
        )
    return scope, warnings


def _lane_tie_costs(
    bundle: CaseBundle,
    model_input: NoModelInput,
    fg_skus: list[str],
    rm_skus: list[str],
    scope: dict[str, tuple[str, ...]],
) -> tuple[dict[tuple[str, str], float], list[str]]:
    """分销边优先序微调（2.5c 拍板 E）：``role == "BACKUP"`` 时 ``0.01 × priority_rank``，缺省 0。

    与 legacy ``planner.py`` 的 ``pref_tie`` 口径一致：只对 ``distribution_edges`` 展开的
    (起点, 终点, SKU) 生效，按该边的 ``lane_id`` 落到具体车道；未登记 ``lane_id`` 时按
    (起点, 终点) 匹配全部车道并在 warnings 中披露。
    """
    warnings: list[str] = []
    _, sup_ids, dc_ids, fac_compat, fg_set, non_rm_fg, dist = _dist_channel_context(
        bundle, fg_skus, rm_skus
    )
    ties: dict[tuple[str, str], float] = {}
    if dist.empty:
        return ties, warnings
    arcs_by_pair: dict[tuple[str, str], list[str]] = {}
    for arc in model_input.arcs:
        arcs_by_pair.setdefault((arc.origin, arc.dest), []).append(arc.lane_id)
    unmatched: list[str] = []
    for rec in dist.to_dict("records"):
        if str(rec.get("role", "PRIMARY")) != "BACKUP":
            continue
        rank = int(rec.get("priority_rank", 1) or 1)
        tie = 0.01 * rank
        if tie <= 0:
            continue
        expanded = _expand_dist_record(rec, dc_ids, fac_compat, sup_ids, fg_set, non_rm_fg)
        if expanded is None:
            continue
        orig, dest, skus = expanded
        lane_id = str(rec.get("lane_id", "") or "")
        if lane_id:
            lane_ids = [lane_id] if any(arc.lane_id == lane_id for arc in model_input.arcs) else []
            if not lane_ids:
                unmatched.append(f"{orig}->{dest}|{lane_id}")
                continue
        else:
            lane_ids = list(arcs_by_pair.get((orig, dest), ()))
            if not lane_ids:
                unmatched.append(f"{orig}->{dest}")
                continue
        for lane in lane_ids:
            carried = scope.get(lane)
            if carried is None:
                continue
            for sku in skus:
                if sku in carried:
                    ties[(lane, sku)] = tie
    if unmatched:
        warnings.append(
            "分销优先序微调：以下 BACKUP 分销边未匹配到 IR 车道，微调未生效："
            f"{', '.join(sorted(set(unmatched))[:10])}"
            f"{' …' if len(set(unmatched)) > 10 else ''}。"
        )
    return ties, warnings


def _share_bounds(
    bundle: CaseBundle,
    model_input: NoModelInput,
    fg_skus: list[str],
    rm_skus: list[str],
    scope: dict[str, tuple[str, ...]],
) -> tuple[tuple[NoShareBound, ...], list[str]]:
    """组内份额硬约束（2.5c 拍板 D）：供应边 (工厂, 原料) 组 + 分销边 (目的站点, 成品) 组。

    与 legacy ``planner.py`` 逐字对齐：纯线性、无 0-1 变量；成员由 IR 判定
    （供应边 ``edge_id`` / 分销边 ``lane_id``）；``SPLIT_RATIO`` 时用 ``split_ratio`` 补齐
    min/max；无法落到 IR 成员的份额边在 warnings 中显式披露，不静默丢弃。
    """
    warnings: list[str] = []
    bounds: list[NoShareBound] = []
    _, sup_ids, dc_ids, fac_compat, fg_set, non_rm_fg, dist = _dist_channel_context(
        bundle, fg_skus, rm_skus
    )
    supply_frame, _, _ = _effective_edges(bundle)
    share_by_edge: dict[str, tuple[float | None, float | None]] = {}
    if not supply_frame.empty:
        for rec in supply_frame.to_dict("records"):
            edge_id = str(rec.get("edge_id", "") or "")
            if not edge_id:
                continue
            share_by_edge[edge_id] = (
                _opt_float(rec.get("min_share_pct")),
                _opt_float(rec.get("max_share_pct")),
            )
    for edge in model_input.supply_edges:
        min_share, max_share = share_by_edge.get(edge.edge_id, (None, None))
        if min_share is None and max_share is None:
            continue
        bounds.append(
            NoShareBound(
                bound_id=f"SSH|{edge.supplier_id}|{edge.factory_id}|{edge.raw_sku_id}",
                scope=SHARE_SCOPE_SUPPLY_EDGE,
                member_id=edge.edge_id,
                group_site_id=edge.factory_id,
                sku_id=edge.raw_sku_id,
                min_share=min_share,
                max_share=max_share,
                description=(
                    f"供应边 {edge.edge_id}（{edge.supplier_id}→{edge.factory_id}，{edge.raw_sku_id}）"
                    "组内采购份额硬约束"
                ),
            )
        )

    arcs_by_pair: dict[tuple[str, str], list[str]] = {}
    for arc in model_input.arcs:
        arcs_by_pair.setdefault((arc.origin, arc.dest), []).append(arc.lane_id)
    dropped: list[str] = []
    if not dist.empty:
        for rec in dist.to_dict("records"):
            min_share = _opt_float(rec.get("min_share_pct"))
            max_share = _opt_float(rec.get("max_share_pct"))
            if str(rec.get("sourcing_policy", "PRIORITY")) == "SPLIT_RATIO":
                split_ratio = _opt_float(rec.get("split_ratio"))
                if split_ratio is not None:
                    if min_share is None:
                        min_share = split_ratio
                    if max_share is None:
                        max_share = split_ratio
            if min_share is None and max_share is None:
                continue
            expanded = _expand_dist_record(rec, dc_ids, fac_compat, sup_ids, fg_set, non_rm_fg)
            if expanded is None:
                continue
            orig, dest, skus = expanded
            lane_id = str(rec.get("lane_id", "") or "")
            if lane_id:
                lane_ids = (
                    [lane_id] if any(arc.lane_id == lane_id for arc in model_input.arcs) else []
                )
                if not lane_ids:
                    dropped.append(f"{orig}->{dest}|{lane_id}")
                    continue
            else:
                lane_ids = list(arcs_by_pair.get((orig, dest), ()))
                if not lane_ids:
                    dropped.append(f"{orig}->{dest}")
                    continue
            for lane in lane_ids:
                carried = scope.get(lane)
                for sku in skus:
                    if carried is not None and sku not in carried:
                        continue
                    bounds.append(
                        NoShareBound(
                            bound_id=f"DSH|{orig}|{dest}|{sku}",
                            scope=SHARE_SCOPE_DIST_LANE,
                            member_id=lane,
                            group_site_id=dest,
                            sku_id=sku,
                            min_share=min_share,
                            max_share=max_share,
                            description=(
                                f"分销边 {orig}→{dest}（车道 {lane}，{sku}）组内调拨份额硬约束"
                            ),
                        )
                    )
    if dropped:
        warnings.append(
            "分销份额硬约束：以下 (起点→终点) 未匹配到 IR 车道，份额约束未生效："
            f"{', '.join(sorted(set(dropped))[:10])}"
            f"{' …' if len(set(dropped)) > 10 else ''}。"
        )
    return tuple(bounds), warnings


def _apply_lane_sparsification(
    model_input: NoModelInput,
    scope: dict[str, tuple[str, ...]],
    ties: dict[tuple[str, str], float],
) -> NoModelInput:
    """按 ``scope`` 收窄车道 ``unit_costs``，并按 ``ties`` 注入优先序微调成本。

    * 未出现在 ``scope`` 中的车道保持原样（稠密），由 warnings 披露；
    * ``tie_costs`` 只登记非零微调，缺省为空 → 既有输入指纹逐字节不变。
    """
    arcs = []
    for arc in model_input.arcs:
        carried = scope.get(arc.lane_id)
        if carried is None:
            arcs.append(arc)
            continue
        unit_costs = tuple((sku, cost) for sku, cost in arc.unit_costs if sku in carried)
        tie_costs = tuple(
            (sku, ties[(arc.lane_id, sku)]) for sku in carried if ties.get((arc.lane_id, sku), 0.0) > 0
        )
        arcs.append(replace(arc, unit_costs=unit_costs, tie_costs=tie_costs))
    return replace(model_input, arcs=tuple(arcs))


def _supplier_direct_supply_prices(
    bundle: CaseBundle,
    model_input: NoModelInput,
    fg_skus: list[str],
    rm_skus: list[str],
    sku_val: dict[str, float],
) -> tuple[dict[tuple[str, str], float], list[str]]:
    """供应商起点直供弧的采购单价（2.5c-S5 拍板①）。

    口径与 legacy ``planner.py`` 一致：只对「供应商→DC 直供成品通路」（``_allowed_trunk_skus``
    中起点为供应商站点的 (起点, 终点)）计采购成本，不覆盖供应商→工厂入厂车道（那条通路走
    ``supply_edges`` 的采购变量 BUY），避免与 L1 采购重复计价。

    单价优先取 ``supplier_catalog`` 中该 (供应商, SKU) 的 ``unit_cost_cny``；缺失时回退 SKU 货值
    ``products.unit_value``（legacy 缺省 100.0），并在 warnings 中显式披露。
    """
    warnings: list[str] = []
    _, sup_ids, _dc_ids, _fac_compat, _fg_set, _non_rm_fg, _dist = _dist_channel_context(
        bundle, fg_skus, rm_skus
    )
    sup_set = set(sup_ids)
    if not sup_set:
        return {}, warnings
    channels = {
        pair: skus
        for pair, skus in _allowed_trunk_skus(bundle, fg_skus, rm_skus).items()
        if pair[0] in sup_set
    }
    if not channels:
        return {}, warnings

    quoted: dict[tuple[str, str], float] = {}
    catalog = bundle.supplier_catalog
    if not catalog.empty:
        for rec in catalog.to_dict("records"):
            supplier_id = rec.get("supplier_id")
            raw_sku_id = rec.get("raw_sku_id")
            unit_cost = _opt_float(rec.get("unit_cost_cny"))
            if supplier_id is None or raw_sku_id is None or unit_cost is None:
                continue
            quoted[(str(supplier_id), str(raw_sku_id))] = unit_cost

    prices: dict[tuple[str, str], float] = {}
    fallback: list[str] = []
    for arc in model_input.arcs:
        skus = channels.get((arc.origin, arc.dest))
        if not skus:
            continue
        for sku in arc.sku_scope():
            if sku not in skus:
                continue
            unit_cost = quoted.get((arc.origin, sku))
            if unit_cost is None:
                unit_cost = float(sku_val.get(sku, 100.0))
                fallback.append(f"{arc.origin}/{sku}")
            if unit_cost <= 0:
                continue
            prices[(arc.lane_id, sku)] = unit_cost
    if fallback:
        detail = ", ".join(sorted(set(fallback))[:10])
        more = f" … 共 {len(set(fallback))} 项" if len(set(fallback)) > 10 else ""
        warnings.append(
            "采购口径：纯分销供应商报价缺失，已按物料货值计提采购成本"
            "（supplier_catalog 无对应 (供应商, SKU) 报价，回退 products.unit_value）："
            f"{detail}{more}。"
        )
    return prices, warnings


def _apply_supply_unit_costs(
    model_input: NoModelInput, prices: dict[tuple[str, str], float]
) -> NoModelInput:
    """把直供采购单价写入车道 ``supply_unit_costs``（2.5c-S5 拍板①）。

    只登记该车道实际承运且已定价的 SKU（按 SKU 升序），未定价车道保持原样
    （``supply_unit_costs`` 为空 → 输入指纹与既有行为逐字节不变）。
    """
    if not prices:
        return model_input
    arcs = []
    for arc in model_input.arcs:
        entries = tuple(
            (sku, prices[(arc.lane_id, sku)])
            for sku in sorted(arc.sku_scope())
            if (arc.lane_id, sku) in prices
        )
        arcs.append(replace(arc, supply_unit_costs=entries) if entries else arc)
    return replace(model_input, arcs=tuple(arcs))


def _build_plan_shipment_df(
    result: NoPlanResult,
    bundle: CaseBundle,
    cfg: SopRunConfig,
    months: list[Any],
    fg_skus: list[str],
    rm_skus: list[str],
) -> tuple[pd.DataFrame, list[str]]:
    """厂际调拨台账：行骨架取 legacy ``allowed_trunk_skus``，数量取 NO ``flows``。"""
    warnings: list[str] = []
    flows = _table(result, "flows")
    allowed = _allowed_trunk_skus(bundle, fg_skus, rm_skus)

    qty_by_key: dict[tuple[str, str, str, str], float] = {}
    lastmile_qty = 0.0
    off_ledger_qty = 0.0
    if not flows.empty:
        for rec in flows.to_dict("records"):
            origin = str(rec["origin_site_id"])
            dest = str(rec["dest_site_id"])
            sku = str(rec["sku_id"])
            qty = float(rec["qty"])
            if (origin, dest) not in allowed:
                lastmile_qty += qty
                continue
            if sku not in allowed[(origin, dest)]:
                off_ledger_qty += qty
                continue
            key = (origin, dest, sku, str(rec["period"]))
            qty_by_key[key] = qty_by_key.get(key, 0.0) + qty
    if lastmile_qty > 0:
        warnings.append(
            f"厂际调拨台账只保留 distribution_edges 覆盖的流向；NO 侧另有 {lastmile_qty:,.2f} 件"
            "末端/其他流向未进入 plan_shipment_df（与 legacy 台账口径一致，详见 NO flows 表）。"
        )
    if off_ledger_qty > 0:
        warnings.append(
            f"NO 在 distribution_edges 覆盖的流向上另有 {off_ledger_qty:,.2f} 件非台账 SKU 流量"
            "（如原料直发），未进入 plan_shipment_df。"
        )

    prev_base = cfg.previous_plan_baseline
    rows: list[dict[str, Any]] = []
    for origin, dest in sorted(allowed):
        skus = sorted(allowed[(origin, dest)])
        for month in months:
            is_frozen = bool(prev_base is not None and month.month_index < cfg.frozen_months)
            for sku in skus:
                qty = qty_by_key.get((origin, dest, sku, month.period_id), 0.0)
                prev_qty = (
                    float(
                        prev_base.trunk_shipment_qty.get(
                            f"{origin}|{dest}|{sku}|{month.month_id}", 0.0
                        )
                    )
                    if prev_base
                    else 0.0
                )
                rows.append(
                    {
                        "period_id": month.month_id,
                        "origin_site_id": origin,
                        "dest_site_id": dest,
                        "sku_id": sku,
                        "planned_qty": round(qty, 2),
                        "prev_planned_qty": round(prev_qty, 2),
                        "is_frozen": is_frozen,
                        "delta_vs_prev": round(qty - prev_qty if prev_base else 0.0, 2),
                    }
                )
    return pd.DataFrame(rows), warnings


def _build_stability_metrics(
    cfg: SopRunConfig,
    result: NoPlanResult,
    plan_production_df: pd.DataFrame,
    plan_shipment_df: pd.DataFrame,
) -> dict[str, Any]:
    prev_base = cfg.previous_plan_baseline
    prod_churn = 0.0
    ship_churn = 0.0
    prev_prod_total = 0.0
    prev_ship_total = 0.0
    frozen_target = 0.0
    frozen_dev = 0.0
    if prev_base is not None:
        for rec in plan_production_df.to_dict("records"):
            prev_qty = float(rec["prev_planned_qty"])
            delta = abs(float(rec["delta_vs_prev"]))
            prev_prod_total += prev_qty
            if bool(rec["is_frozen"]):
                frozen_target += prev_qty
                frozen_dev += delta
            else:
                prod_churn += delta
        for rec in plan_shipment_df.to_dict("records"):
            prev_qty = float(rec["prev_planned_qty"])
            delta = abs(float(rec["delta_vs_prev"]))
            prev_ship_total += prev_qty
            if bool(rec["is_frozen"]):
                frozen_target += prev_qty
                frozen_dev += delta
            else:
                ship_churn += delta

    return {
        "has_previous_baseline": prev_base is not None,
        "previous_plan_id": prev_base.plan_id if prev_base else None,
        "frozen_months": cfg.frozen_months,
        "slushy_months": cfg.slushy_months,
        "churn_penalty_cny_per_unit": cfg.churn_penalty_cny_per_unit,
        "firm_work_orders_count": len(cfg.firm_work_orders),
        "prod_churn_qty": round(prod_churn, 2),
        "prod_churn_pct": round(prod_churn / max(1e-6, prev_prod_total) * 100.0, 2)
        if prev_prod_total > 0
        else 0.0,
        "shipment_churn_qty": round(ship_churn, 2),
        "shipment_churn_pct": round(ship_churn / max(1e-6, prev_ship_total) * 100.0, 2)
        if prev_ship_total > 0
        else 0.0,
        "churn_penalty_cost_cny": round(float(result.cost_breakdown.get("防抖动惩罚", 0.0)), 2),
        "frozen_lock_adherence_pct": round(
            max(0.0, 1.0 - frozen_dev / max(1e-6, frozen_target)) * 100.0, 2
        )
        if frozen_target > 0
        else 100.0,
    }


def _build_slack_records(
    result: NoPlanResult,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[str],
]:
    """从 NO ``relaxations`` 表构造 legacy 诊断入参（无对应键的返回空列表 + warnings）。"""
    warnings: list[str] = []
    relaxations = _table(result, "relaxations")
    firm_records: list[dict[str, Any]] = []
    freeze_records: list[dict[str, Any]] = []
    wh_records: list[dict[str, Any]] = []
    freeze_by_key: dict[tuple[str, str], float] = {}

    if not relaxations.empty:
        for rec in relaxations.to_dict("records"):
            kind = str(rec.get("kind"))
            key = str(rec.get("key"))
            period = str(rec.get("period"))
            qty = float(rec.get("qty") or 0.0)
            if kind == "FSLK":
                line_id, _, sku_id = key.partition("|")
                firm_records.append(
                    {
                        "line_id": line_id,
                        "sku_id": sku_id,
                        "period_id": period,
                        "slack_qty": qty,
                    }
                )
            elif kind in ("FUP", "FDN"):
                freeze_by_key[(key, period)] = freeze_by_key.get((key, period), 0.0) + qty
            elif kind in ("SFUP", "SFDN"):
                parts = key.split("|")
                entity = f"{parts[0]}->{parts[1]}|{parts[2]}" if len(parts) == 3 else key
                freeze_by_key[(entity, period)] = freeze_by_key.get((entity, period), 0.0) + qty
            elif kind == "WSLK":
                wh_records.append({"site_id": key, "period_id": period, "slack_pallets": qty})

    for (entity, period), qty in sorted(freeze_by_key.items()):
        freeze_records.append({"entity_id": entity, "period_id": period, "slack_qty": qty})

    warnings.append(
        "诊断口径：NO 无「产线工时硬冲突松弛」表，cap_slack_records 置空（不臆造）；"
        "锁定工单缺口 / 冻结区偏离 / 库容打穿来自 NO relaxations 表。"
    )
    return [], firm_records, freeze_records, wh_records, warnings


def _build_cost_breakdown(
    result: NoPlanResult,
    monthly_totals: dict[str, float],
) -> tuple[dict[str, float], list[str]]:
    warnings: list[str] = []
    breakdown = {key: round(float(monthly_totals.get(key, 0.0)), 2) for key in _LEGACY_COST_KEYS}
    lane_cost = round(float(result.cost_breakdown.get("运输成本", 0.0)), 2)
    tie_cost = round(float(result.cost_breakdown.get(TIE_COST_LABEL, 0.0)), 2)
    shortage_cost = round(float(result.cost_breakdown.get("缺货惩罚", 0.0)), 2)
    penalty = round(sum(float(result.cost_breakdown.get(label, 0.0)) for label in _PENALTY_LABELS), 2)
    breakdown["lane_transport_cny"] = lane_cost
    breakdown["tie_break_cost_cny"] = tie_cost
    breakdown["shortage_penalty_cny"] = shortage_cost
    breakdown["unallocated_penalty_cny"] = penalty
    if penalty > 0:
        warnings.append(
            f"非经营罚金合计 {penalty:,.2f} 元未按期分摊（诊断松弛 / 锁定工单缺口 / 冻结区偏离 / "
            "防抖动 / 产能阻尼），已单列 unallocated_penalty_cny。"
        )
    if lane_cost > 0:
        warnings.append(
            f"NO 对未被运力池覆盖的车道计收运输成本 {lane_cost:,.2f} 元，legacy 无此成本项。"
        )
    if tie_cost > 0:
        warnings.append(
            f"NO 按分销边 BACKUP 优先序计收微调成本 {tie_cost:,.2f} 元（0.01 × priority_rank），"
            "已单列 tie_break_cost_cny。"
        )
    total = round(sum(breakdown.values()), 2)
    delta = abs(total - float(result.objective_total))
    if delta > 1e-2:
        warnings.append(
            f"成本分解合计 {total:,.2f} 与 NO 目标值 {float(result.objective_total):,.2f} 相差 "
            f"{delta:,.2f}，请核对模块目标项。"
        )
    return breakdown, warnings


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------


def solve_sop_plan_via_no(
    bundle: CaseBundle,
    config: SopRunConfig | None = None,
    sop_package: SopDataPackage | None = None,
    constraint_hooks: tuple[Any, ...] | list[Any] | None = None,
) -> SopPlanResult:
    """用 NO 内核求解 S&OP 18 个月产-仓-运联合优化，返回与 legacy 同构的结果包。"""
    started = time.monotonic()
    cfg = config or SopRunConfig()
    if cfg.granularity not in _SUPPORTED_GRANULARITIES:
        raise ValueError(
            f"适配层只支持 granularity ∈ {_SUPPORTED_GRANULARITIES}，实际为 {cfg.granularity!r}。"
        )
    is_hybrid = cfg.granularity == _HYBRID_GRANULARITY
    if is_hybrid and cfg.previous_plan_baseline is not None:
        raise ValueError(
            "hybrid_12w_15m 下不支持上期基线 / 冻结区 / 防抖动：legacy 为「该月各桶合计」口径，"
            "NO rolling_stability 为逐期口径，无法忠实表达（2.5c 拍板⑤：fail-closed）。"
        )
    preset = _STRATEGY_PRESETS[cfg.strategy]
    pkg = sop_package or build_sop_data_package(
        bundle,
        horizon_months=cfg.horizon_months,
        demand_version=cfg.demand_version,
    )
    months = list(pkg.periods_monthly)
    fg_skus, rm_skus = _sku_sets(bundle, pkg)
    sku_val = {str(r["sku_id"]): float(r["unit_value"]) for _, r in bundle.products.iterrows()}

    periods, bucket_month, buckets_by_month = _build_period_plan(months, cfg.granularity)
    if is_hybrid:
        demand_orders, demand_warnings, price_by_sku = _build_demand_orders_hybrid(
            bundle, pkg, months, buckets_by_month
        )
    else:
        demand_orders, demand_warnings, price_by_sku = _build_demand_orders(bundle, pkg, months)
    no_config, config_warnings = _build_no_config(cfg, preset, periods, price_by_sku, sku_val)
    if is_hybrid and (cfg.frozen_months or cfg.slushy_months):
        no_config = replace(no_config, frozen_periods=0, slushy_periods=0)
        config_warnings.append(
            "hybrid 口径：frozen_months / slushy_months 在无上期基线时不生效，"
            "已按 0 传入（避免按桶数误折算）。"
        )
    outage_windows, event_warnings = _translate_events(bundle, months)
    view = _build_view(
        bundle, pkg, cfg, demand_orders, buckets_by_month if is_hybrid else None
    )

    model_input = compile_no_model_input(view, no_config, periods=periods)
    model_input = attach_no_l1(model_input, view)
    rules, hook_warnings, applied_hooks = _translate_hooks(
        tuple(constraint_hooks or ()),
        bundle,
        fg_skus,
        view.get("supply_edges"),
        model_input.supply_edges,
    )
    if outage_windows or rules:
        model_input = replace(
            model_input,
            outage_windows=tuple(outage_windows),
            business_rules=tuple(rules),
        )

    # 2.5c-S3 拍板 B+C（稀疏化）/ D（份额硬约束）/ E（分销优先序微调）
    lane_scope, scope_warnings = _lane_sku_scope(bundle, model_input, fg_skus, rm_skus)
    lane_ties, tie_warnings = _lane_tie_costs(
        bundle, model_input, fg_skus, rm_skus, lane_scope
    )
    share_bounds, share_warnings = _share_bounds(
        bundle, model_input, fg_skus, rm_skus, lane_scope
    )
    model_input = _apply_lane_sparsification(model_input, lane_scope, lane_ties)
    # 2.5c-S5 拍板①：供应商起点直供弧的采购单价（进目标函数，独立归集为采购成本）
    supply_prices, supply_price_warnings = _supplier_direct_supply_prices(
        bundle, model_input, fg_skus, rm_skus, sku_val
    )
    model_input = _apply_supply_unit_costs(model_input, supply_prices)
    if share_bounds:
        model_input = replace(model_input, share_bounds=share_bounds)
    # 3.0-2：按实际已登记的 L3 能力改写「未建模能力」假设行（未登记时逐字不动）
    model_input = refresh_unmodeled_assumptions(model_input)

    modules = list(default_l1_modules(no_config, model_input))
    if outage_windows:
        modules.append(OutageWindowsModule())
    if rules:
        modules.append(CustomConstraintsModule())
    if share_bounds:
        modules.append(ShareBoundsModule())

    result = run_no_plan(model_input, no_config, tuple(modules))
    warnings = [
        *_STATIC_CALIBER_WARNINGS,
        *demand_warnings,
        *config_warnings,
        *event_warnings,
        *hook_warnings,
        *scope_warnings,
        *tie_warnings,
        *share_warnings,
        *supply_price_warnings,
        *list(result.warnings),
    ]
    if is_hybrid:
        warnings.append(
            "hybrid 口径：NO 的自有库容与溢流仓容量不按期折算（2.5b 既有口径），"
            "前 3 个月的每个周桶各自享有整月库容上限；月度台账峰值取各桶 max。"
        )

    if result.status not in ("OPTIMAL", "FEASIBLE"):
        return _build_unsolved_result(bundle, cfg, pkg, preset, result, warnings, started)

    weekly_detail: list[dict[str, Any]] = []
    if is_hybrid:
        weekly_detail = _build_weekly_bucket_detail(result, model_input, bucket_month)
        result, rollup_warnings = _rollup_result_to_months(result, model_input, bucket_month)
        warnings.extend(rollup_warnings)
        warnings.append(
            "hybrid 口径：六张会议台账按 M01..M18 归集（流量/成本求和、库存取首桶期初 + 末桶期末、"
            "峰值取 max、比率重算、增班与溢流仓按桶 capacity_scale 折算后求和）；"
            "周桶明细保留在 summary.weekly_bucket_detail。"
        )

    production_load_df = _build_production_load_df(result, model_input, months)
    warehouse_load_df, wh_warnings = _build_warehouse_load_df(result, model_input, bundle, months)
    transport_load_df, tr_warnings = _build_transport_load_df(result, model_input, months)
    sku_price = {sku: sku_val.get(sku, 100.0) * 1.45 for sku in fg_skus}
    sku_price.update(price_by_sku)
    monthly_pnl_df, monthly_totals, pnl_warnings = _build_monthly_pnl_df(
        result, model_input, months, sku_price, sku_val, fg_skus, rm_skus
    )
    plan_production_df = _build_plan_production_df(result, bundle, cfg, months)
    plan_shipment_df, ship_warnings = _build_plan_shipment_df(
        result, bundle, cfg, months, fg_skus, rm_skus
    )
    stability_metrics = _build_stability_metrics(cfg, result, plan_production_df, plan_shipment_df)
    cost_breakdown, cost_warnings = _build_cost_breakdown(result, monthly_totals)
    cap_slack, firm_slack, freeze_slack, wh_slack, slack_warnings = _build_slack_records(result)
    diagnostics = build_sop_diagnostics(
        cap_slack_records=cap_slack,
        firm_slack_records=firm_slack,
        freeze_slack_records=freeze_slack,
        wh_slack_records=wh_slack,
        pnl_df=monthly_pnl_df,
        transport_load_df=transport_load_df,
        bundle=bundle,
    )
    warnings.extend(
        [*wh_warnings, *tr_warnings, *pnl_warnings, *ship_warnings, *cost_warnings, *slack_warnings]
    )

    total_demand = float(monthly_pnl_df["demand_qty"].sum()) if not monthly_pnl_df.empty else 0.0
    total_delivered = (
        float(monthly_pnl_df["delivered_qty"].sum()) if not monthly_pnl_df.empty else 0.0
    )
    total_shortage = (
        float(monthly_pnl_df["shortage_qty"].sum()) if not monthly_pnl_df.empty else 0.0
    )
    total_revenue = float(monthly_pnl_df["revenue_cny"].sum()) if not monthly_pnl_df.empty else 0.0
    total_cost = round(sum(cost_breakdown[key] for key in _LEGACY_COST_KEYS), 2)
    gross_margin = round(total_revenue - total_cost, 2)

    summary = {
        "strategy": cfg.strategy,
        "strategy_label_zh": str(preset["label_zh"]),
        "granularity": cfg.granularity,
        "demand_version": pkg.demand_version,
        "horizon_months": pkg.horizon_months,
        "solver_name": result.solver,
        "solver_status": result.status,
        "solver_mip_gap": round(result.mip_gap, 6) if result.mip_gap is not None else None,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "total_demand_qty": round(total_demand, 2),
        "total_delivered_qty": round(total_delivered, 2),
        "total_shortage_qty": round(total_shortage, 2),
        "fill_rate": round(total_delivered / max(1e-6, total_demand), 4),
        "revenue_cny": round(total_revenue, 2),
        "total_cost_cny": total_cost,
        "gross_margin_cny": gross_margin,
        "gross_margin_ratio": round(gross_margin / max(1e-6, total_revenue), 4),
        "peak_working_capital_cny": round(monthly_totals.get("peak_working_capital_cny", 0.0), 2),
        "prod_overflow_months": int((production_load_df["status_level"] == "OVERFLOW").sum())
        if not production_load_df.empty
        else 0,
        "wh_overflow_months": int((warehouse_load_df["status_level"] == "OVERFLOW").sum())
        if not warehouse_load_df.empty
        else 0,
        "transport_overflow_months": int((transport_load_df["status_level"] == "OVERFLOW").sum())
        if not transport_load_df.empty
        else 0,
        "derived_tables": pkg.derived_tables,
        "has_hard_conflicts": any(item["severity"] == "CRITICAL" for item in diagnostics),
        "has_iis": False,
        "iis_member_count": 0,
        "diagnostics_count": len(diagnostics),
        "prod_churn_pct": stability_metrics["prod_churn_pct"],
        "applied_hooks": applied_hooks,
        "graph_stats": {
            "supply_edges": len(model_input.supply_edges),
            "manufacturing_edges": len(model_input.manufacturing_edges),
            "trunk_distribution_edges": len(bundle.distribution_edges),
        },
        # NO 侧增量披露（legacy 无对应键）
        "no_objective_total_cny": round(float(result.objective_total), 2),
        "no_kpi_publishable": result.kpi_publishable,
        "no_kpi_gate_reason": result.kpi_gate_reason,
        "no_modules": list(result.modules),
        "no_input_fingerprint": result.input_fingerprint,
        "no_config_fingerprint": result.config_fingerprint,
        "no_output_fingerprint": result.output_fingerprint,
        "no_assumptions": list(result.assumptions),
        # 2.5c 拍板⑤：周桶明细（增量键；月桶粒度下为空列表）
        "weekly_bucket_detail": weekly_detail,
    }

    return SopPlanResult(
        case_id=bundle.manifest.case_id,
        scenario_id=bundle.scenario_id,
        strategy=cfg.strategy,
        strategy_label_zh=str(preset["label_zh"]),
        granularity=cfg.granularity,
        demand_version=pkg.demand_version,
        solver_name=result.solver,
        solver_status=result.status,
        elapsed_seconds=round(time.monotonic() - started, 3),
        summary=summary,
        cost_breakdown_cny=cost_breakdown,
        production_load_df=production_load_df,
        warehouse_load_df=warehouse_load_df,
        transport_load_df=transport_load_df,
        monthly_pnl_df=monthly_pnl_df,
        warnings=warnings,
        plan_production_df=plan_production_df,
        plan_shipment_df=plan_shipment_df,
        stability_metrics=stability_metrics,
        diagnostics=diagnostics,
        iis_report=None,
    )


def _build_unsolved_result(
    bundle: CaseBundle,
    cfg: SopRunConfig,
    pkg: SopDataPackage,
    preset: dict[str, Any],
    result: NoPlanResult,
    warnings: list[str],
    started: float,
) -> SopPlanResult:
    """不可行 / 未取得可行解：与 legacy 一致返回空台账 + IIS 报告。"""
    if result.iis is None:
        raise RuntimeError(f"S&OP 18 个月优化未找到可行解: {result.status}")
    iis_report = build_iis_report_from_no_iis(result.iis)
    members = iis_report["members"]
    warnings.append(
        "IIS 报告已按 legacy 键集合装配（has_iis / method / member_count / members / summary_zh …），"
        "NO 原生结构（constraints / var_bounds）保留在 iis_report.no_native。"
    )
    diagnostics = [
        {
            "severity": "CRITICAL",
            "category": "NO_UNSOLVED",
            "period_id": "ALL",
            "entity_id": "MODEL",
            "shortfall_value": float(len(members)),
            "unit": "条冲突约束",
            "summary_zh": line,
            "suggested_actions_zh": [],
        }
        for line in result.diagnostics
    ]
    summary = {
        "strategy": cfg.strategy,
        "strategy_label_zh": str(preset["label_zh"]),
        "granularity": cfg.granularity,
        "demand_version": pkg.demand_version,
        "horizon_months": pkg.horizon_months,
        "solver_name": result.solver,
        "solver_status": result.status,
        "solver_mip_gap": None,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "total_demand_qty": 0.0,
        "total_delivered_qty": 0.0,
        "total_shortage_qty": 0.0,
        "fill_rate": 0.0,
        "revenue_cny": 0.0,
        "total_cost_cny": 0.0,
        "gross_margin_cny": 0.0,
        "gross_margin_ratio": 0.0,
        "peak_working_capital_cny": 0.0,
        "prod_overflow_months": 0,
        "wh_overflow_months": 0,
        "transport_overflow_months": 0,
        "derived_tables": pkg.derived_tables,
        "has_hard_conflicts": True,
        "has_iis": True,
        "iis_member_count": len(members),
        "diagnostics_count": len(diagnostics),
        "prod_churn_pct": 0.0,
        "applied_hooks": [],
        "graph_stats": {
            "supply_edges": 0,
            "manufacturing_edges": 0,
            "trunk_distribution_edges": len(bundle.distribution_edges),
        },
        "no_objective_total_cny": 0.0,
        "no_kpi_publishable": result.kpi_publishable,
        "no_kpi_gate_reason": result.kpi_gate_reason,
        "no_modules": list(result.modules),
        "no_input_fingerprint": result.input_fingerprint,
        "no_config_fingerprint": result.config_fingerprint,
        "no_output_fingerprint": result.output_fingerprint,
        "no_assumptions": list(result.assumptions),
        "weekly_bucket_detail": [],
    }
    return SopPlanResult(
        case_id=bundle.manifest.case_id,
        scenario_id=bundle.scenario_id,
        strategy=cfg.strategy,
        strategy_label_zh=str(preset["label_zh"]),
        granularity=cfg.granularity,
        demand_version=pkg.demand_version,
        solver_name=result.solver,
        solver_status=result.status,
        elapsed_seconds=round(time.monotonic() - started, 3),
        summary=summary,
        cost_breakdown_cny=dict.fromkeys(_LEGACY_COST_KEYS, 0.0),
        production_load_df=pd.DataFrame(),
        warehouse_load_df=pd.DataFrame(),
        transport_load_df=pd.DataFrame(),
        monthly_pnl_df=pd.DataFrame(),
        warnings=warnings,
        stability_metrics={},
        diagnostics=diagnostics,
        iis_report=iis_report,
    )


def diagnose_sop_infeasibility_via_no(
    bundle: CaseBundle,
    config: SopRunConfig | None = None,
    sop_package: SopDataPackage | None = None,
    constraint_hooks: tuple[Any, ...] | list[Any] | None = None,
) -> dict[str, Any]:
    """以严格硬约束模式执行不可行冲突核（IIS）溯源诊断（NO 内核；返回结构与 legacy 同名函数一致）。"""
    base_cfg = config or SopRunConfig()
    strict_cfg = base_cfg.model_copy(update={"strict_hard_constraints": True})
    res = solve_sop_plan_via_no(
        bundle=bundle,
        config=strict_cfg,
        sop_package=sop_package,
        constraint_hooks=constraint_hooks,
    )
    is_feas = res.solver_status in ("OPTIMAL", "FEASIBLE")
    return {
        "feasible": is_feas,
        "solver_name": res.solver_name,
        "solver_status": res.solver_status,
        "elapsed_seconds": res.elapsed_seconds,
        "iis_report": res.iis_report,
        "diagnostics": res.diagnostics,
        "summary": res.summary,
    }


def compare_sop_strategies_via_no(
    bundle: CaseBundle,
    horizon_months: int = 18,
    granularity: str = "monthly_18",
    demand_version: str = "CONSENSUS",
    strategies: list[SopStrategyPreset] | None = None,
    sop_package: SopDataPackage | None = None,
    frozen_months: int = 0,
    slushy_months: int = 0,
    churn_penalty_cny_per_unit: float = 0.0,
    firm_work_orders: list[Any] | None = None,
    previous_plan_baseline: PreviousPlanBaseline | None = None,
    constraint_hooks: tuple[Any, ...] | list[Any] | None = None,
    solver_preference: SolverPreference = "AUTO",
    mip_gap: float = 0.005,
    time_limit_seconds: float = 120.0,
    strict_hard_constraints: bool = False,
    require_full_demand_fulfillment: bool = False,
) -> tuple[pd.DataFrame, dict[SopStrategyPreset, SopPlanResult]]:
    """一键运行多套 S&OP 平衡策略（NO 内核），输出并排财务与资源瓶颈对比矩阵。"""
    pkg = sop_package or build_sop_data_package(
        bundle,
        horizon_months=horizon_months,
        demand_version=demand_version,
    )
    chosen = strategies or ["baseline_rigid", "prebuild_overflow", "flex_capacity", "mip_optimal"]
    results: dict[SopStrategyPreset, SopPlanResult] = {}
    rows: list[dict[str, Any]] = []
    for st in chosen:
        res = solve_sop_plan_via_no(
            bundle=bundle,
            config=SopRunConfig(
                horizon_months=horizon_months,
                granularity=granularity,  # type: ignore[arg-type]
                demand_version=demand_version,
                strategy=st,
                solver_preference=solver_preference,
                mip_gap=mip_gap,
                time_limit_seconds=time_limit_seconds,
                strict_hard_constraints=strict_hard_constraints,
                require_full_demand_fulfillment=require_full_demand_fulfillment,
                frozen_months=frozen_months,
                slushy_months=slushy_months,
                churn_penalty_cny_per_unit=churn_penalty_cny_per_unit,
                firm_work_orders=list(firm_work_orders or []),
                previous_plan_baseline=previous_plan_baseline,
            ),
            sop_package=pkg,
            constraint_hooks=constraint_hooks,
        )
        results[st] = res
        rows.append(
            {
                **res.summary,
                "overflow_warehouse_rent_cny": res.cost_breakdown_cny["overflow_warehouse_rent_cny"],
                "extra_shift_and_overtime_cny": res.cost_breakdown_cny["extra_shift_and_overtime_cny"],
                "subcontract_cost_cny": res.cost_breakdown_cny["subcontract_cost_cny"],
                "spot_transport_cny": res.cost_breakdown_cny["spot_transport_cny"],
            }
        )
    return pd.DataFrame(rows), results
