"""第一阶段人工复核导出包（阶段 S4：导出标准生产/调拨/运力建议至 CSV 与 Excel 供复核后导入 ERP）。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    from engine.sop.contracts import SopPlanResult


def export_sop_plan_for_erp_review(
    result: SopPlanResult,
    out_dir: Path,
    file_prefix: str = "sop_erp_review",
) -> dict[str, Path]:
    """将 S&OP 规划结果导出为可供计划员复核签字的标准 CSV 套件与单文件 Excel 工作簿。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    prod_df = (
        result.plan_production_df.copy()
        if not result.plan_production_df.empty
        else pd.DataFrame(
            columns=[
                "period_id",
                "factory_id",
                "line_id",
                "sku_id",
                "planned_qty",
                "prev_planned_qty",
                "firm_locked_qty",
                "is_frozen",
                "delta_vs_prev",
            ]
        )
    )
    if not prod_df.empty:
        prod_df = prod_df[prod_df["planned_qty"] > 1e-4].reset_index(drop=True)
        prod_df.insert(0, "case_id", result.case_id)
        prod_df.insert(1, "scenario_id", result.scenario_id)
        prod_df.insert(2, "demand_version", result.demand_version)
        prod_df["erp_order_action"] = prod_df.apply(
            lambda r: "KEEP_FROZEN" if bool(r["is_frozen"]) else ("REVISE" if float(r["prev_planned_qty"]) > 0 else "CREATE"),
            axis=1,
        )

    ship_df = (
        result.plan_shipment_df.copy()
        if not result.plan_shipment_df.empty
        else pd.DataFrame(
            columns=[
                "period_id",
                "origin_site_id",
                "dest_site_id",
                "sku_id",
                "planned_qty",
                "prev_planned_qty",
                "is_frozen",
                "delta_vs_prev",
            ]
        )
    )
    if not ship_df.empty:
        ship_df = ship_df[ship_df["planned_qty"] > 1e-4].reset_index(drop=True)
        ship_df.insert(0, "case_id", result.case_id)
        ship_df.insert(1, "scenario_id", result.scenario_id)
        ship_df["erp_sto_action"] = ship_df.apply(
            lambda r: "KEEP_FROZEN" if bool(r["is_frozen"]) else "PLANNED_STO",
            axis=1,
        )

    tr_df = result.transport_load_df.copy() if not result.transport_load_df.empty else pd.DataFrame()
    if not tr_df.empty:
        tr_df["total_required_pallets"] = (
            tr_df["contract_used_pallets"] + tr_df["spot_used_pallets"]
        ).round(2)

    diag_df = pd.DataFrame(result.diagnostics) if result.diagnostics else pd.DataFrame(
        [{"severity": "INFO", "summary_zh": "无硬冲突或明显超限诊断条目。"}]
    )

    stab_rows = [
        {"metric": k, "value": v}
        for k, v in {
            "case_id": result.case_id,
            "scenario_id": result.scenario_id,
            "strategy": result.strategy,
            "demand_version": result.demand_version,
            "solver_status": result.solver_status,
            **result.summary,
            **result.stability_metrics,
        }.items()
        if not isinstance(v, (list, dict))
    ]
    summary_df = pd.DataFrame(stab_rows)

    p_prod = out_dir / "erp_planned_production_orders.csv"
    p_sto = out_dir / "erp_stock_transfer_orders.csv"
    p_tms = out_dir / "tms_carrier_capacity_plan.csv"
    p_xlsx = out_dir / f"{file_prefix}.xlsx"

    prod_df.to_csv(p_prod, index=False, encoding="utf-8-sig")
    ship_df.to_csv(p_sto, index=False, encoding="utf-8-sig")
    tr_df.to_csv(p_tms, index=False, encoding="utf-8-sig")

    with pd.ExcelWriter(p_xlsx, engine="openpyxl") as writer:
        summary_df.to_excel(writer, sheet_name="Summary_Stability", index=False)
        prod_df.to_excel(writer, sheet_name="Planned_Production", index=False)
        ship_df.to_excel(writer, sheet_name="Stock_Transfers", index=False)
        tr_df.to_excel(writer, sheet_name="Transport_Capacity", index=False)
        diag_df.to_excel(writer, sheet_name="Conflict_Diagnostics", index=False)

    return {
        "planned_production_csv": p_prod,
        "stock_transfers_csv": p_sto,
        "transport_capacity_csv": p_tms,
        "review_workbook_xlsx": p_xlsx,
    }
