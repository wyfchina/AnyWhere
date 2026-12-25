"""anyLogistix 3.4.3 Network Optimization (NO) 结果通用解析器与 A/B 双模对账器（零案例硬编码）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import openpyxl
import pandas as pd

from engine.scenario_loader import CaseBundle

if TYPE_CHECKING:
    from engine.sop.contracts import SopPlanResult


def _classify_load_level(util_ratio: float, overflow_used: bool = False) -> str:
    if overflow_used or util_ratio > 1.001:
        return "OVERFLOW"
    if util_ratio >= 0.90:
        return "CRITICAL"
    if util_ratio >= 0.75:
        return "WARN"
    return "OK"


@dataclass
class AlxNoParsedResult:
    """模式 A（ALX 3.4.3 NO CPLEX）结果标准化解析包（与模式 B 同口径）。"""

    source_path: str
    iteration: int
    currency: str
    cny_per_usd: float
    summary: dict[str, Any]
    cost_breakdown_cny: dict[str, float]
    production_load_df: pd.DataFrame
    warehouse_load_df: pd.DataFrame
    transport_load_df: pd.DataFrame
    monthly_pnl_df: pd.DataFrame
    raw_tables: dict[str, pd.DataFrame] = field(default_factory=dict)

    def to_heatmap_records(self) -> list[dict[str, Any]]:
        """生成与模式 B ``SopPlanResult.to_heatmap_records()`` 完全一致的 18 个月热力图明细。"""
        records: list[dict[str, Any]] = []
        for _, r in self.production_load_df.iterrows():
            records.append(
                {
                    "group": "PRODUCTION",
                    "group_label": "生产产线",
                    "entity_id": str(r["line_id"]),
                    "parent_id": str(r["factory_id"]),
                    "period_id": str(r["period_id"]),
                    "utilization_ratio": float(r["utilization_ratio"]),
                    "status_level": str(r["status_level"]),
                    "metric_detail": {
                        "produced_qty": float(r["produced_qty"]),
                        "max_throughput_qty": float(r["max_throughput_qty"]),
                        "production_cost_cny": float(r["production_cost_cny"]),
                        "penalty_cny": float(r["penalty_cny"]),
                    },
                }
            )
        for _, r in self.warehouse_load_df.iterrows():
            records.append(
                {
                    "group": "WAREHOUSE",
                    "group_label": "仓储库容",
                    "entity_id": str(r["site_id"]),
                    "parent_id": str(r["site_type"]),
                    "period_id": str(r["period_id"]),
                    "utilization_ratio": float(r["storage_utilization_ratio"]),
                    "status_level": str(r["status_level"]),
                    "metric_detail": {
                        "own_capacity_pallets": float(r["own_capacity_pallets"]),
                        "stored_pallets": float(r["stored_pallets"]),
                        "overflow_penalty_cny": float(r["overflow_penalty_cny"]),
                    },
                }
            )
        for _, r in self.transport_load_df.iterrows():
            records.append(
                {
                    "group": "TRANSPORT",
                    "group_label": "物流运力",
                    "entity_id": str(r["pool_id"]),
                    "parent_id": str(r["scope"]),
                    "period_id": str(r["period_id"]),
                    "utilization_ratio": float(r["utilization_ratio"]),
                    "status_level": str(r["status_level"]),
                    "metric_detail": {
                        "contract_cap_pallets": float(r["contract_cap_pallets"]),
                        "contract_used_pallets": float(r["contract_used_pallets"]),
                        "spot_used_pallets": float(r["spot_used_pallets"]),
                    },
                }
            )
        return records


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        out = float(val)
        return default if pd.isna(out) else out
    except (TypeError, ValueError):
        return default


def _load_no_tables(path_or_dir: Path) -> dict[str, pd.DataFrame]:
    """从单工作簿 ``All （所有数据）.xlsx`` 或多文件目录加载全部 ALX NO 结果统计表。"""
    target = Path(path_or_dir)
    if target.is_file():
        files = [target]
    elif target.is_dir():
        files = sorted(
            f for f in target.glob("*.xlsx") if not f.name.startswith("~$")
        )
    else:
        raise FileNotFoundError(f"未找到 ALX NO 结果文件或目录: {target}")

    if not files:
        raise FileNotFoundError(f"目录下无 .xlsx 文件: {target}")

    # 若存在 All 汇总导出文件则优先读取（避免重复叠加单页重复文件）
    all_candidates = [f for f in files if f.name.lower().startswith("all")]
    chosen_files = all_candidates[:1] if all_candidates else files

    tables: dict[str, pd.DataFrame] = {}
    for fp in chosen_files:
        wb = openpyxl.load_workbook(fp, read_only=True, data_only=True)
        try:
            for sname in wb.sheetnames:
                ws = wb[sname]
                rows = list(ws.iter_rows(values_only=True))
                if not rows:
                    continue
                stat_name = sname
                for meta_row in rows[:5]:
                    if meta_row and str(meta_row[0] or "").strip() == "Statistics list":
                        raw_stat = str(meta_row[1] or "").strip()
                        if raw_stat.startswith("[") and raw_stat.endswith("]"):
                            raw_stat = raw_stat[1:-1]
                        if raw_stat:
                            stat_name = raw_stat
                        break
                hdr_idx: int | None = None
                for i, r in enumerate(rows[:15]):
                    if r and str(r[0] or "").strip() == "Iteration":
                        hdr_idx = i
                        break
                if hdr_idx is None:
                    continue
                cols = [
                    str(c).strip() if c is not None else f"col_{idx}"
                    for idx, c in enumerate(rows[hdr_idx])
                ]
                data_rows = [
                    list(r[: len(cols)])
                    for r in rows[hdr_idx + 1 :]
                    if r and any(v is not None for v in r)
                ]
                tables[stat_name] = pd.DataFrame(data_rows, columns=cols)
        finally:
            wb.close()
    return tables


def _filter_iteration(df: pd.DataFrame | None, iteration: int) -> pd.DataFrame:
    if df is None or df.empty or "Iteration" not in df.columns:
        return pd.DataFrame()
    sub = df[pd.to_numeric(df["Iteration"], errors="coerce") == float(iteration)].copy()
    return sub if not sub.empty else df.copy()


def parse_alx_no_results(
    path_or_dir: Path | str,
    bundle: CaseBundle | None = None,
    iteration: int = 1,
    cny_per_usd: float | None = None,
) -> AlxNoParsedResult:
    """解析 ALX 3.4.3 Network Optimization 结果工作簿为 S&OP 18 个月统一结构。"""
    target = Path(path_or_dir)
    fx = float(cny_per_usd or (bundle.manifest.cny_per_usd if bundle else 7.2))
    raw_tables = _load_no_tables(target)

    site_type_map: dict[str, str] = {}
    if bundle is not None:
        site_type_map = {
            str(r["site_id"]): str(r["site_type"]) for _, r in bundle.sites.iterrows()
        }

    # 1. 总体财务统计（Overall Stats Table）
    overall_df = _filter_iteration(raw_tables.get("Overall Stats Table"), iteration)
    overall_row = overall_df.iloc[0].to_dict() if not overall_df.empty else {}

    def _abs_cny(col: str) -> float:
        return round(abs(_safe_float(overall_row.get(col))) * fx, 2)

    rev_cny = round(_safe_float(overall_row.get("Revenue")) * fx, 2)
    supply_cny = _abs_cny("Supply Cost")
    prod_cny = _abs_cny("Production Cost")
    trans_cny = _abs_cny("Transportation Cost")
    in_proc_cny = _abs_cny("Inbound Processing Cost")
    out_proc_cny = _abs_cny("Outbound Processing Cost")
    carrying_cny = _abs_cny("Carrying Cost")
    other_cost_cny = _abs_cny("Other Cost")
    penalties_cny = _abs_cny("Penalties")
    handling_cny = round(in_proc_cny + out_proc_cny + carrying_cny, 2)
    variable_cost_cny = round(
        supply_cny + prod_cny + trans_cny + handling_cny + penalties_cny, 2
    )
    total_cost_cny = round(variable_cost_cny + other_cost_cny, 2)
    gross_margin_cny = round(rev_cny - total_cost_cny, 2)

    # 2. 需求履行台账（Demand Fulfillment Table）
    dem_df = _filter_iteration(raw_tables.get("Demand Fulfillment Table"), iteration)
    total_dem = 0.0
    total_deliv = 0.0
    dem_by_period: dict[str, dict[str, float]] = {}
    if not dem_df.empty:
        for _, r in dem_df.iterrows():
            pid = str(r.get("Period", ""))
            dq = _safe_float(r.get("Demand Max"))
            sq = _safe_float(r.get("Satisfied"))
            rv = _safe_float(r.get("Revenue, total")) * fx
            pen = _safe_float(r.get("Penalty")) * fx
            total_dem += dq
            total_deliv += sq
            bucket = dem_by_period.setdefault(
                pid, {"demand_qty": 0.0, "delivered_qty": 0.0, "revenue_cny": 0.0, "penalty_cny": 0.0}
            )
            bucket["demand_qty"] += dq
            bucket["delivered_qty"] += sq
            bucket["revenue_cny"] += rv
            bucket["penalty_cny"] += pen

    # 3. 生产负荷（Production Cost Table 按 Factory × Period 聚合）
    prod_df = _filter_iteration(raw_tables.get("Production Cost Table"), iteration)
    prod_rows: list[dict[str, Any]] = []
    prod_cost_by_period: dict[str, float] = {}
    if not prod_df.empty:
        # Max Throughput 为每个 (Facility, Product, Period) 的上限，按工厂合并估算工厂月产能上限
        for (fid, pid), grp in prod_df.groupby(["Facility", "Period"], sort=True):
            produced = float(pd.to_numeric(grp["Amount"], errors="coerce").fillna(0.0).sum())
            # 同一工厂下同族 SKU 共享总产线工时，取最大单项上限或加权代表上限估算工厂月产能利用率
            max_cap = float(pd.to_numeric(grp["Max Throughput"], errors="coerce").fillna(0.0).max())
            p_cost = float(pd.to_numeric(grp["Production Cost"], errors="coerce").fillna(0.0).sum()) * fx
            p_pen = float(pd.to_numeric(grp["Production Penalty"], errors="coerce").fillna(0.0).sum()) * fx
            util = round(produced / max(1e-6, max_cap), 4) if max_cap > 0 else 0.0
            prod_rows.append(
                {
                    "factory_id": str(fid),
                    "line_id": f"{fid}_AGG",
                    "period_id": str(pid),
                    "produced_qty": round(produced, 2),
                    "max_throughput_qty": round(max_cap, 2),
                    "production_cost_cny": round(p_cost, 2),
                    "penalty_cny": round(p_pen, 2),
                    "utilization_ratio": util,
                    "status_level": _classify_load_level(util, overflow_used=(p_pen > 0.1)),
                }
            )
            prod_cost_by_period[str(pid)] = prod_cost_by_period.get(str(pid), 0.0) + p_cost + p_pen
    production_load_df = pd.DataFrame(prod_rows)

    # 4. 仓储托盘库容（Shared Storages Constraints Table）
    sto_con_df = _filter_iteration(raw_tables.get("Shared Storages Constraints Table"), iteration)
    wh_rows: list[dict[str, Any]] = []
    if not sto_con_df.empty:
        for _, r in sto_con_df.iterrows():
            wid = str(r.get("Facilities", ""))
            pid = str(r.get("Period", ""))
            sto = _safe_float(r.get("Storage"))
            s_max = max(1e-6, _safe_float(r.get("Storage Max"), 1.0))
            pen = _safe_float(r.get("Penalty")) * fx
            util = round(sto / s_max, 4)
            wh_rows.append(
                {
                    "site_id": wid,
                    "site_type": site_type_map.get(wid, "DC"),
                    "period_id": pid,
                    "own_capacity_pallets": round(s_max, 2),
                    "stored_pallets": round(sto, 2),
                    "overflow_penalty_cny": round(pen, 2),
                    "storage_utilization_ratio": util,
                    "status_level": _classify_load_level(util, overflow_used=(pen > 0.1)),
                }
            )
    warehouse_load_df = pd.DataFrame(wh_rows)

    # 5. 物流运力池（Shared Flow Constraints Table: (All products) + pallet）
    flow_con_df = _filter_iteration(raw_tables.get("Shared Flow Constraints Table"), iteration)
    tr_rows: list[dict[str, Any]] = []
    if not flow_con_df.empty:
        pal_sub = flow_con_df[
            (flow_con_df["Products"].astype(str) == "(All products)")
            & (flow_con_df["Unit"].astype(str) == "pallet")
        ].copy()
        if not pal_sub.empty:
            for (pid, orig, dest), grp in pal_sub.groupby(["Period", "From", "To"], sort=True):
                # Flow Over Cost > 0 或上限较大者为长协主路径，其余为现货外协路径
                g_sorted = grp.sort_values(
                    by=["Flow Over Cost", "Flow Max, volume"],
                    ascending=[False, False],
                )
                con_row = g_sorted.iloc[0]
                con_cap = max(1e-6, _safe_float(con_row.get("Flow Max, volume"), 1.0))
                con_used = _safe_float(con_row.get("Flow, volume"))
                spot_used = (
                    float(
                        pd.to_numeric(g_sorted.iloc[1:]["Flow, volume"], errors="coerce")
                        .fillna(0.0)
                        .sum()
                    )
                    if len(g_sorted) > 1
                    else 0.0
                )
                util = round((con_used + spot_used) / con_cap, 4)
                dest_s = str(dest)
                scope = "LASTMILE_REGION" if dest_s == "Customers" else "INTERPLANT_TRUNK"
                pool_id = (
                    f"POOL_LM_{orig}"
                    if scope == "LASTMILE_REGION"
                    else f"POOL_TRUNK_{orig}_{dest_s}"
                )
                tr_rows.append(
                    {
                        "pool_id": pool_id,
                        "scope": scope,
                        "origin_site_id": str(orig),
                        "dest_site_or_region": "*" if dest_s == "Customers" else dest_s,
                        "period_id": str(pid),
                        "contract_cap_pallets": round(con_cap, 2),
                        "contract_used_pallets": round(con_used, 2),
                        "spot_used_pallets": round(spot_used, 2),
                        "utilization_ratio": util,
                        "status_level": _classify_load_level(util, overflow_used=(spot_used > 0.1)),
                    }
                )
    transport_load_df = pd.DataFrame(tr_rows)

    # 6. 逐月 P&L 明细（联合 Product Flows / Storage by Product / Other Costs）
    pflows_df = _filter_iteration(raw_tables.get("Product Flows Table"), iteration)
    sto_prod_df = _filter_iteration(raw_tables.get("Storage by Product Table"), iteration)
    other_df = _filter_iteration(raw_tables.get("Other Costs Table"), iteration)

    flow_costs_m: dict[str, dict[str, float]] = {}
    if not pflows_df.empty:
        for pid, grp in pflows_df.groupby("Period"):
            flow_costs_m[str(pid)] = {
                "supply_cny": float(pd.to_numeric(grp["Supply Cost"], errors="coerce").fillna(0.0).sum()) * fx,
                "transport_cny": float(pd.to_numeric(grp["Transportation Cost, total"], errors="coerce").fillna(0.0).sum()) * fx,
                "handling_cny": (
                    float(pd.to_numeric(grp["In Processing Cost, total"], errors="coerce").fillna(0.0).sum())
                    + float(pd.to_numeric(grp["Out Processing Cost, total"], errors="coerce").fillna(0.0).sum())
                )
                * fx,
            }
    carry_m: dict[str, float] = {}
    if not sto_prod_df.empty:
        for pid, grp in sto_prod_df.groupby("Period"):
            carry_m[str(pid)] = float(pd.to_numeric(grp["Total Carrying Cost"], errors="coerce").fillna(0.0).sum()) * fx
    other_m: dict[str, float] = {}
    if not other_df.empty:
        for pid, grp in other_df.groupby("Period"):
            other_m[str(pid)] = float(pd.to_numeric(grp["Other Cost, per period"], errors="coerce").fillna(0.0).sum()) * fx

    all_periods = sorted(
        set(dem_by_period.keys()) | set(flow_costs_m.keys()) | set(prod_cost_by_period.keys()),
        key=lambda x: (len(x), x),
    )
    pnl_rows: list[dict[str, Any]] = []
    for pid in all_periods:
        db = dem_by_period.get(pid, {"demand_qty": 0.0, "delivered_qty": 0.0, "revenue_cny": 0.0, "penalty_cny": 0.0})
        fc = flow_costs_m.get(pid, {"supply_cny": 0.0, "transport_cny": 0.0, "handling_cny": 0.0})
        m_prod = prod_cost_by_period.get(pid, 0.0)
        m_carry = carry_m.get(pid, 0.0)
        m_other = other_m.get(pid, 0.0)
        m_var = fc["supply_cny"] + m_prod + fc["transport_cny"] + fc["handling_cny"] + m_carry + db["penalty_cny"]
        m_tot = m_var + m_other
        m_rev = db["revenue_cny"]
        dq = db["demand_qty"]
        sq = db["delivered_qty"]
        pnl_rows.append(
            {
                "period_id": pid,
                "demand_qty": round(dq, 2),
                "delivered_qty": round(sq, 2),
                "shortage_qty": round(max(0.0, dq - sq), 2),
                "fill_rate": round(sq / max(1e-6, dq), 4),
                "revenue_cny": round(m_rev, 2),
                "variable_cost_cny": round(m_var, 2),
                "other_fixed_cost_cny": round(m_other, 2),
                "total_cost_cny": round(m_tot, 2),
                "gross_margin_cny": round(m_rev - m_tot, 2),
            }
        )
    monthly_pnl_df = pd.DataFrame(pnl_rows)

    cost_breakdown = {
        "procurement_cost_cny": supply_cny,
        "manufacturing_cost_cny": prod_cny,
        "transport_cost_cny": trans_cny,
        "holding_and_handling_cny": handling_cny,
        "penalties_cny": penalties_cny,
        "other_facility_fixed_cost_cny": other_cost_cny,
    }
    summary = {
        "mode": "MODE_A_ALX_NO",
        "source_path": str(target),
        "iteration": iteration,
        "horizon_months": len(all_periods),
        "total_demand_qty": round(total_dem, 2),
        "total_delivered_qty": round(total_deliv, 2),
        "total_shortage_qty": round(max(0.0, total_dem - total_deliv), 2),
        "fill_rate": round(total_deliv / max(1e-6, total_dem), 4),
        "revenue_cny": rev_cny,
        "variable_cost_cny": variable_cost_cny,
        "other_facility_fixed_cost_cny": other_cost_cny,
        "total_cost_cny": total_cost_cny,
        "gross_margin_cny": gross_margin_cny,
        "gross_margin_ratio": round(gross_margin_cny / max(1e-6, rev_cny), 4),
        "prod_overflow_months": int((production_load_df["status_level"] == "OVERFLOW").sum()) if not production_load_df.empty else 0,
        "wh_overflow_months": int((warehouse_load_df["status_level"] == "OVERFLOW").sum()) if not warehouse_load_df.empty else 0,
        "transport_overflow_months": int((transport_load_df["status_level"] == "OVERFLOW").sum()) if not transport_load_df.empty else 0,
        "parsed_tables": sorted(raw_tables.keys()),
    }

    return AlxNoParsedResult(
        source_path=str(target),
        iteration=iteration,
        currency=bundle.manifest.currency if bundle else "CNY",
        cny_per_usd=fx,
        summary=summary,
        cost_breakdown_cny=cost_breakdown,
        production_load_df=production_load_df,
        warehouse_load_df=warehouse_load_df,
        transport_load_df=transport_load_df,
        monthly_pnl_df=monthly_pnl_df,
        raw_tables=raw_tables,
    )


def reconcile_sop_mode_a_vs_b(
    mode_a: AlxNoParsedResult,
    mode_b: SopPlanResult,
) -> dict[str, Any]:
    """量化对账模式 A（ALX NO CPLEX）与模式 B（OR-Tools MIP）的营收、成本、满足率与分月偏差。"""
    sa = mode_a.summary
    sb = mode_b.summary

    def _pct_diff(va: float, vb: float) -> float:
        denom = max(1e-6, abs(va))
        return round((vb - va) / denom * 100.0, 3)

    rev_a = float(sa["revenue_cny"])
    rev_b = float(sb["revenue_cny"])
    var_a = float(sa["variable_cost_cny"])
    tot_a = float(sa["total_cost_cny"])
    tot_b = float(sb["total_cost_cny"])

    b_cb = mode_b.cost_breakdown_cny
    a_cb = mode_a.cost_breakdown_cny
    cost_items = [
        {
            "item": "原料采购成本",
            "mode_a_cny": a_cb["procurement_cost_cny"],
            "mode_b_cny": b_cb["procurement_cost_cny"],
            "delta_cny": round(b_cb["procurement_cost_cny"] - a_cb["procurement_cost_cny"], 2),
        },
        {
            "item": "生产加工与弹性人工",
            "mode_a_cny": a_cb["manufacturing_cost_cny"],
            "mode_b_cny": round(
                b_cb["manufacturing_cost_cny"]
                + b_cb["extra_shift_and_overtime_cny"]
                + b_cb["subcontract_cost_cny"],
                2,
            ),
            "delta_cny": round(
                b_cb["manufacturing_cost_cny"]
                + b_cb["extra_shift_and_overtime_cny"]
                + b_cb["subcontract_cost_cny"]
                - a_cb["manufacturing_cost_cny"],
                2,
            ),
        },
        {
            "item": "干线与区域运费（含现货）",
            "mode_a_cny": a_cb["transport_cost_cny"],
            "mode_b_cny": round(b_cb["contract_transport_cny"] + b_cb["spot_transport_cny"], 2),
            "delta_cny": round(
                b_cb["contract_transport_cny"] + b_cb["spot_transport_cny"] - a_cb["transport_cost_cny"],
                2,
            ),
        },
        {
            "item": "仓储持有、装卸与外租",
            "mode_a_cny": round(a_cb["holding_and_handling_cny"] + a_cb["penalties_cny"], 2),
            "mode_b_cny": round(b_cb["holding_and_handling_cny"] + b_cb["overflow_warehouse_rent_cny"], 2),
            "delta_cny": round(
                b_cb["holding_and_handling_cny"]
                + b_cb["overflow_warehouse_rent_cny"]
                - (a_cb["holding_and_handling_cny"] + a_cb["penalties_cny"]),
                2,
            ),
        },
        {
            "item": "场地固定费用 (Other Cost)",
            "mode_a_cny": a_cb["other_facility_fixed_cost_cny"],
            "mode_b_cny": 0.0,
            "delta_cny": round(-a_cb["other_facility_fixed_cost_cny"], 2),
        },
    ]

    # 按月对比表
    ma_pnl = mode_a.monthly_pnl_df.set_index("period_id") if not mode_a.monthly_pnl_df.empty else pd.DataFrame()
    mb_pnl = mode_b.monthly_pnl_df.set_index("period_id") if not mode_b.monthly_pnl_df.empty else pd.DataFrame()
    periods = sorted(set(ma_pnl.index) | set(mb_pnl.index), key=lambda x: (len(x), x))
    monthly_cmp: list[dict[str, Any]] = []
    for p in periods:
        ra = float(ma_pnl.loc[p, "revenue_cny"]) if p in ma_pnl.index else 0.0
        rb = float(mb_pnl.loc[p, "revenue_cny"]) if p in mb_pnl.index else 0.0
        fa = float(ma_pnl.loc[p, "fill_rate"]) if p in ma_pnl.index else 0.0
        fb = float(mb_pnl.loc[p, "fill_rate"]) if p in mb_pnl.index else 0.0
        va = float(ma_pnl.loc[p, "variable_cost_cny"]) if p in ma_pnl.index else 0.0
        cb = float(mb_pnl.loc[p, "total_cost_cny"]) if p in mb_pnl.index else 0.0
        monthly_cmp.append(
            {
                "period_id": p,
                "mode_a_revenue_cny": round(ra, 2),
                "mode_b_revenue_cny": round(rb, 2),
                "mode_a_fill_rate": round(fa, 4),
                "mode_b_fill_rate": round(fb, 4),
                "mode_a_var_cost_cny": round(va, 2),
                "mode_b_var_cost_cny": round(cb, 2),
            }
        )

    return {
        "mode_a_summary": sa,
        "mode_b_summary": sb,
        "headline_diffs": {
            "demand_qty_diff": round(float(sb["total_demand_qty"]) - float(sa["total_demand_qty"]), 2),
            "fill_rate_diff": round(float(sb["fill_rate"]) - float(sa["fill_rate"]), 4),
            "revenue_diff_cny": round(rev_b - rev_a, 2),
            "revenue_diff_pct": _pct_diff(rev_a, rev_b),
            "variable_cost_diff_cny": round(tot_b - var_a, 2),
            "variable_cost_diff_pct": _pct_diff(var_a, tot_b),
            "total_cost_diff_cny": round(tot_b - tot_a, 2),
            "total_cost_diff_pct": _pct_diff(tot_a, tot_b),
            "other_fixed_cost_note": (
                f"ALX NO 计入 Facility Expenses 固定场地费用 ¥{a_cb['other_facility_fixed_cost_cny']:,.0f}，"
                "剔除该固定项后两者为同口径可变运营成本。"
            ),
        },
        "cost_comparison": cost_items,
        "monthly_comparison": monthly_cmp,
    }
