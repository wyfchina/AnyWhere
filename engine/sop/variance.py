"""月度 Plan vs Actual（计划 vs 实绩）滚动偏差归因与下月校准建议（阶段 S4）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pandas as pd
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from engine.sop.contracts import SopPlanResult


class MonthlyActualRecord(BaseModel):
    """单月从 ERP/MES/TMS 回收的实绩台账。"""

    period_id: str = Field(min_length=1)
    demand_actual_qty: float | None = Field(default=None, ge=0.0)
    delivered_actual_qty: float | None = Field(default=None, ge=0.0)
    production_actual_by_line: dict[str, float] = Field(default_factory=dict)
    shipment_actual_by_pool: dict[str, float] = Field(default_factory=dict)
    freight_actual_cny: float | None = Field(default=None, ge=0.0)
    prod_cost_actual_cny: float | None = Field(default=None, ge=0.0)
    ending_inventory_actual_qty: float | None = Field(default=None, ge=0.0)


@dataclass
class PlanVsActualReport:
    """月度计划与实绩复盘对比报告。"""

    case_id: str
    scenario_id: str
    strategy: str
    evaluated_periods: list[str]
    headline_kpis: dict[str, Any]
    monthly_variance_df: pd.DataFrame
    line_variance_df: pd.DataFrame
    attribution_notes_zh: list[str] = field(default_factory=list)
    next_cycle_calibration_hints: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "scenario_id": self.scenario_id,
            "strategy": self.strategy,
            "evaluated_periods": self.evaluated_periods,
            "headline_kpis": self.headline_kpis,
            "monthly_variance": self.monthly_variance_df.to_dict("records") if not self.monthly_variance_df.empty else [],
            "line_variance": self.line_variance_df.to_dict("records") if not self.line_variance_df.empty else [],
            "attribution_notes_zh": self.attribution_notes_zh,
            "next_cycle_calibration_hints": self.next_cycle_calibration_hints,
        }

    def to_markdown(self) -> str:
        k = self.headline_kpis
        lines = [
            f"# 月度 Plan vs Actual 滚动复盘报告（{self.case_id} / {self.scenario_id}）",
            "",
            f"- 复盘月份：{', '.join(self.evaluated_periods) if self.evaluated_periods else '无'}",
            f"- 需求预测平均误差 (WAPE)：`{k.get('demand_wape_pct', 0.0):.1f}%` | 偏差方向 (Bias)：`{k.get('demand_bias_pct', 0.0):+.1f}%`",
            f"- 产线产量达成率：`{k.get('production_attainment_pct', 0.0):.1f}%`",
            f"- 物流运费偏差：`{k.get('freight_variance_cny', 0.0):+,.0f}` 元（`{k.get('freight_variance_pct', 0.0):+.1f}%`）",
            "",
            "## 自动归因结论",
        ]
        for note in self.attribution_notes_zh:
            lines.append(f"- {note}")
        return "\n".join(lines) + "\n"


def _parse_actuals_input(actuals: list[MonthlyActualRecord] | pd.DataFrame) -> list[MonthlyActualRecord]:
    if isinstance(actuals, list):
        return actuals
    if actuals.empty:
        return []
    records: list[MonthlyActualRecord] = []
    for pid, grp in actuals.groupby("period_id"):
        first = grp.iloc[0]
        line_map: dict[str, float] = {}
        if "line_id" in grp.columns and "actual_produced_qty" in grp.columns:
            for _, r in grp.iterrows():
                if pd.notna(r["line_id"]) and pd.notna(r["actual_produced_qty"]):
                    lid = str(r["line_id"])
                    line_map[lid] = line_map.get(lid, 0.0) + float(r["actual_produced_qty"])
        pool_map: dict[str, float] = {}
        if "pool_id" in grp.columns and "actual_shipped_pallets" in grp.columns:
            for _, r in grp.iterrows():
                if pd.notna(r["pool_id"]) and pd.notna(r["actual_shipped_pallets"]):
                    pl = str(r["pool_id"])
                    pool_map[pl] = pool_map.get(pl, 0.0) + float(r["actual_shipped_pallets"])

        def _opt_float(col: str) -> float | None:
            if col in grp.columns and pd.notna(first[col]):
                return float(first[col])
            return None

        records.append(
            MonthlyActualRecord(
                period_id=str(pid),
                demand_actual_qty=_opt_float("demand_actual_qty"),
                delivered_actual_qty=_opt_float("delivered_actual_qty"),
                production_actual_by_line=line_map,
                shipment_actual_by_pool=pool_map,
                freight_actual_cny=_opt_float("freight_actual_cny"),
                prod_cost_actual_cny=_opt_float("prod_cost_actual_cny"),
                ending_inventory_actual_qty=_opt_float("ending_inventory_actual_qty"),
            )
        )
    return records


def evaluate_plan_vs_actual(
    plan_result: SopPlanResult,
    actuals: list[MonthlyActualRecord] | pd.DataFrame,
) -> PlanVsActualReport:
    """将 S&OP 批准计划与 ERP/MES/TMS 月度实绩逐项对账并给出下月调参建议。"""
    parsed = _parse_actuals_input(actuals)
    pnl_map = {str(r["period_id"]): r for _, r in plan_result.monthly_pnl_df.iterrows()}

    plan_prod_df = plan_result.plan_production_df
    plan_by_line_period: dict[tuple[str, str], float] = {}
    if not plan_prod_df.empty:
        for (pid, lid), grp in plan_prod_df.groupby(["period_id", "line_id"]):
            plan_by_line_period[(str(pid), str(lid))] = float(grp["planned_qty"].sum())

    # 计划运费（来自 transport_load_df + pnl）
    plan_freight_by_period: dict[str, float] = {}
    if not plan_result.transport_load_df.empty:
        # 使用 monthly_pnl 中的运费口径估算或从 transport_load_df 汇总
        for pid, r in pnl_map.items():
            # 保底取 spot + 估算长协
            plan_freight_by_period[pid] = float(r.get("spot_transport_cny", 0.0))

    # 若 plan_result 带有总长协运费，按各期托盘占比分摊以便月度对比
    tot_con_fr = float(plan_result.cost_breakdown_cny.get("contract_transport_cny", 0.0))
    if tot_con_fr > 0 and not plan_result.transport_load_df.empty:
        tr_df = plan_result.transport_load_df
        tot_con_pal = max(1e-6, float(tr_df["contract_used_pallets"].sum()))
        for pid, grp in tr_df.groupby("period_id"):
            p_str = str(pid)
            share = float(grp["contract_used_pallets"].sum()) / tot_con_pal
            plan_freight_by_period[p_str] = plan_freight_by_period.get(p_str, 0.0) + tot_con_fr * share

    monthly_rows: list[dict[str, Any]] = []
    line_rows: list[dict[str, Any]] = []
    sum_dem_plan = 0.0
    sum_dem_act = 0.0
    sum_dem_abs_err = 0.0
    sum_prod_plan = 0.0
    sum_prod_act = 0.0
    sum_fr_plan = 0.0
    sum_fr_act = 0.0

    for act in parsed:
        pid = act.period_id
        pr = pnl_map.get(pid, {})
        dem_p = float(pr.get("demand_qty", 0.0))
        dem_a = float(act.demand_actual_qty) if act.demand_actual_qty is not None else dem_p
        del_p = float(pr.get("delivered_qty", 0.0))
        del_a = float(act.delivered_actual_qty) if act.delivered_actual_qty is not None else del_p

        # 产线汇总
        period_lines = {lid for (p, lid) in plan_by_line_period if p == pid} | set(act.production_actual_by_line.keys())
        p_prod_tot = 0.0
        a_prod_tot = 0.0
        for lid in sorted(period_lines):
            lp = plan_by_line_period.get((pid, lid), 0.0)
            la = float(act.production_actual_by_line.get(lid, lp))
            p_prod_tot += lp
            a_prod_tot += la
            att = (la / lp * 100.0) if lp > 1e-6 else (100.0 if la <= 1e-6 else 0.0)
            line_rows.append(
                {
                    "period_id": pid,
                    "line_id": lid,
                    "planned_qty": round(lp, 1),
                    "actual_qty": round(la, 1),
                    "variance_qty": round(la - lp, 1),
                    "attainment_pct": round(att, 1),
                }
            )

        fr_p = plan_freight_by_period.get(pid, 0.0)
        fr_a = float(act.freight_actual_cny) if act.freight_actual_cny is not None else fr_p

        sum_dem_plan += dem_p
        sum_dem_act += dem_a
        sum_dem_abs_err += abs(dem_a - dem_p)
        sum_prod_plan += p_prod_tot
        sum_prod_act += a_prod_tot
        sum_fr_plan += fr_p
        sum_fr_act += fr_a

        dem_bias = ((dem_a - dem_p) / dem_p * 100.0) if dem_p > 1e-6 else 0.0
        prod_att = (a_prod_tot / p_prod_tot * 100.0) if p_prod_tot > 1e-6 else 100.0
        fr_diff = fr_a - fr_p
        monthly_rows.append(
            {
                "period_id": pid,
                "demand_plan_qty": round(dem_p, 1),
                "demand_actual_qty": round(dem_a, 1),
                "demand_bias_pct": round(dem_bias, 1),
                "delivered_plan_qty": round(del_p, 1),
                "delivered_actual_qty": round(del_a, 1),
                "prod_plan_qty": round(p_prod_tot, 1),
                "prod_actual_qty": round(a_prod_tot, 1),
                "prod_attainment_pct": round(prod_att, 1),
                "freight_plan_cny": round(fr_p, 0),
                "freight_actual_cny": round(fr_a, 0),
                "freight_variance_cny": round(fr_diff, 0),
                "ending_inv_actual_qty": round(act.ending_inventory_actual_qty, 1)
                if act.ending_inventory_actual_qty is not None
                else None,
            }
        )

    dem_wape = (sum_dem_abs_err / max(1e-6, sum_dem_act) * 100.0) if sum_dem_act > 0 else 0.0
    dem_bias_tot = ((sum_dem_act - sum_dem_plan) / max(1e-6, sum_dem_plan) * 100.0) if sum_dem_plan > 0 else 0.0
    prod_att_tot = (sum_prod_act / max(1e-6, sum_prod_plan) * 100.0) if sum_prod_plan > 0 else 100.0
    fr_var_cny = sum_fr_act - sum_fr_plan
    fr_var_pct = (fr_var_cny / max(1e-6, sum_fr_plan) * 100.0) if sum_fr_plan > 0 else 0.0

    # 自动归因与下月校准建议
    notes: list[str] = []
    line_df = pd.DataFrame(line_rows)
    suggested_line_ratios: dict[str, float] = {}
    if not line_df.empty:
        for lid, grp in line_df.groupby("line_id"):
            avg_att = float(grp["attainment_pct"].mean()) / 100.0
            if avg_att < 0.92:
                clipped = round(max(0.55, min(0.94, avg_att * 0.94)), 4)
                suggested_line_ratios[str(lid)] = clipped
                notes.append(
                    f"产线 {lid} 实绩平均达成率仅 {avg_att * 100:.1f}%（低于计划基准），建议下月滚动将有效产能折损系数下调至 {clipped * 100:.1f}%。"
                )

    if abs(dem_bias_tot) >= 8.0:
        direction = "高于" if dem_bias_tot > 0 else "低于"
        notes.append(
            f"实际市场需求整体{direction}计划预测 {abs(dem_bias_tot):.1f}%（WAPE {dem_wape:.1f}%），建议在下月 S&OP 前同步修订需求预测版本。"
        )
    if fr_var_pct >= 10.0:
        notes.append(
            f"实际物流运费超出计划 {fr_var_cny:,.0f} 元（+{fr_var_pct:.1f}%），需核查是否因长协运力未按配额发运被迫转走高价现货。"
        )
    if not notes:
        notes.append("本月计划与实绩在需求、产线产出及运费三项偏差均处于可控区间，无需大幅调整基线参数。")

    hints: dict[str, Any] = {
        "suggested_calibrated_line_ratios": suggested_line_ratios,
        "recommended_demand_adjustment_factor": round(sum_dem_act / max(1e-6, sum_dem_plan), 4)
        if sum_dem_plan > 0
        else 1.0,
    }

    return PlanVsActualReport(
        case_id=plan_result.case_id,
        scenario_id=plan_result.scenario_id,
        strategy=plan_result.strategy,
        evaluated_periods=[r.period_id for r in parsed],
        headline_kpis={
            "demand_wape_pct": round(dem_wape, 2),
            "demand_bias_pct": round(dem_bias_tot, 2),
            "production_attainment_pct": round(prod_att_tot, 2),
            "freight_variance_cny": round(fr_var_cny, 2),
            "freight_variance_pct": round(fr_var_pct, 2),
        },
        monthly_variance_df=pd.DataFrame(monthly_rows),
        line_variance_df=line_df,
        attribution_notes_zh=notes,
        next_cycle_calibration_hints=hints,
    )
