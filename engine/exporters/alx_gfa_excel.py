"""通用、案例无关的 anyLogistix 3.4.3 33-Sheet GFA（重心选址）导出器。

以实测模板 ``冷链（多梯队）.xlsx`` 为基准底板，用于当 18 个月 S&OP 热力图暴露某区域
长期库容/吞吐缺口时，导出标准 GFA 工作簿评估增设新 DC 的最优物理坐标。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl

from engine.exporters._alx_common import naive_dt
from engine.exporters.alx_excel import _patch_ooxml_for_alx, _replace_sheet_rows
from engine.exporters.alx_no_excel import ALX_BUILTIN_UNITS, _resolve_template
from engine.scenario_loader import CaseBundle
from engine.sop.contracts import SopDataPackage, build_sop_data_package


def export_sop_to_alx_gfa_excel(
    bundle: CaseBundle,
    out_path: Path,
    sop_package: SopDataPackage | None = None,
    horizon_months: int = 18,
    demand_version: str = "CONSENSUS",
    include_existing_dcs: bool = True,
    template_path: Path | None = None,
) -> Path:
    """将 ``CaseBundle`` 与 S&OP 月度需求导出为 ALX 3.4.3 33-Sheet GFA 选址工作簿。"""
    pkg = sop_package or build_sop_data_package(
        bundle,
        horizon_months=horizon_months,
        demand_version=demand_version,
    )
    tpl = _resolve_template(bundle, template_path, "alx_gfa_template_path")
    wb = openpyxl.load_workbook(tpl, data_only=False)
    ccy = bundle.manifest.alx_export_currency

    months = pkg.periods_monthly
    horizon_start = naive_dt(months[0].start_at)
    horizon_end = naive_dt(months[-1].end_at)
    assert horizon_start is not None and horizon_end is not None

    sites_df = bundle.sites
    products_df = bundle.products
    finished_df = products_df[products_df["product_family"].astype(str) != "RAW_MAT"]
    if finished_df.empty:
        finished_df = products_df

    # 1. Scenario settings
    _replace_sheet_rows(
        wb,
        "Scenario settings",
        [
            ["Creation date", horizon_start],
            ["Description", f"{bundle.scenario_id} · GFA 增仓选址分析 ({pkg.demand_version})"],
            ["Name", f"{bundle.scenario_id}_GFA"],
            ["Scenario Version", bundle.manifest.scenario_version],
            ["Type", "GFA"],
        ],
    )

    # 2. Periods（GFA 汇总周期）
    _replace_sheet_rows(
        wb,
        "Periods",
        [
            [
                "Basic period",
                "Basic period",
                horizon_start,
                datetime(horizon_end.year, horizon_end.month, horizon_end.day, 0, 0, 0),
                1.0,
            ]
        ],
    )

    # 3. Locations / Customers / Distribution Centers / Factories / Suppliers
    loc_rows: list[list[Any]] = []
    cust_rows: list[list[Any]] = []
    dc_rows: list[list[Any]] = []
    fac_rows: list[list[Any]] = []
    sup_rows: list[list[Any]] = []
    cust_ids: list[str] = []
    dc_ids: list[str] = []
    sup_ids: list[str] = []

    for _, r in sites_df.iterrows():
        sid = str(r["site_id"])
        stype = str(r["site_type"])
        loc_name = f"{sid}_loc"
        city = str(r.get("city") or sid)
        region = str(r.get("region") or "")
        country = str(r.get("country") or bundle.manifest.default_country)
        loc_rows.append([loc_name, "", loc_name, city, region, country, None, float(r["latitude"]), float(r["longitude"]), False])
        if stype == "CUSTOMER":
            cust_ids.append(sid)
            cust_rows.append([sid, sid, "Customer", loc_name, "Include", 116.0])
        elif stype in ("DC", "CROSS_DOCK") and include_existing_dcs:
            dc_ids.append(sid)
            dc_rows.append([sid, sid, "DC", loc_name, "Include", 114.0])
        elif stype == "FACTORY":
            fac_rows.append([sid, sid, "Factory", loc_name, "Include", 115.0])
        elif stype == "SUPPLIER":
            sup_ids.append(sid)
            sup_rows.append([sid, sid, "Supplier", loc_name, "Include", 117.0])

    _replace_sheet_rows(wb, "Locations", loc_rows)
    _replace_sheet_rows(wb, "Customers", cust_rows)
    _replace_sheet_rows(wb, "Distribution Centers", dc_rows)
    _replace_sheet_rows(wb, "Factories", fac_rows)
    _replace_sheet_rows(wb, "Suppliers", sup_rows)
    _replace_sheet_rows(wb, "Suppliers Products", [[s, "(All products)"] for s in sup_ids])

    # 4. Groups & Sourcing
    groups_rows: list[list[Any]] = []
    if cust_ids:
        groups_rows.append(["Customers", "Customers", None])
    if dc_ids:
        groups_rows.append(["DCs", "DCs", None])
    if sup_ids:
        groups_rows.append(["Suppliers", "Suppliers", None])
    _replace_sheet_rows(wb, "Groups", groups_rows)
    _replace_sheet_rows(wb, "Groups Customers", [["Customers", c] for c in cust_ids])
    _replace_sheet_rows(wb, "Groups Sites", [["DCs", d] for d in dc_ids])
    _replace_sheet_rows(wb, "Groups Suppliers", [["Suppliers", s] for s in sup_ids])
    _replace_sheet_rows(wb, "Groups Groups", [])

    # 5. Products, Units, Unit Conversions
    prod_rows: list[list[Any]] = []
    unit_set: set[str] = set()
    conv_rows: list[list[Any]] = []
    conv_idx = 1
    for _, pr in finished_df.iterrows():
        sku = str(pr["sku_id"])
        u = str(pr["base_unit"])
        unit_set.add(u)
        prod_rows.append([sku, str(pr["sku_name"]), u])
        conv_rows.append([f"Conv_{conv_idx}", sku, 1.0, float(pr["unit_weight_kg"]), "kg"])
        conv_idx += 1
        conv_rows.append([f"Conv_{conv_idx}", sku, 1.0, float(pr["unit_volume_m3"]), "m³"])
        conv_idx += 1
    _replace_sheet_rows(wb, "Products", prod_rows)
    custom_units = sorted(u for u in unit_set if u.strip().lower() not in ALX_BUILTIN_UNITS)
    _replace_sheet_rows(wb, "Units", [[u, u] for u in custom_units])
    _replace_sheet_rows(wb, "Unit Conversions", conv_rows)

    # 6. Sourcing（多梯队场景映射已有 DC，若不保留既有 DC 则清空由 GFA 重新聚类）
    sourcing_rows: list[list[Any]] = []
    if include_existing_dcs and not pkg.monthly_demand_plan.empty:
        seen_pairs: set[tuple[str, str, str]] = set()
        for _, dr in pkg.monthly_demand_plan.iterrows():
            cid = str(dr["customer_or_region_id"])
            did = str(dr.get("dc_id") or "")
            sku = str(dr["sku_id"])
            if did in dc_ids and (cid, sku, did) not in seen_pairs:
                seen_pairs.add((cid, sku, did))
                sourcing_rows.append([f"Src_{len(sourcing_rows) + 1}", cid, sku, did, "Basic period", "Include"])
    _replace_sheet_rows(wb, "Sourcing", sourcing_rows)

    # 7. Demand（18 个月月均值按月频次 PeriodicDemand 写入）
    dem_rows: list[list[Any]] = []
    total_months = max(1, len(months))
    if not pkg.monthly_demand_plan.empty:
        agg = pkg.monthly_demand_plan.groupby(["customer_or_region_id", "sku_id"], as_index=False)["forecast_qty"].sum()
        for idx_d, (_, dr) in enumerate(agg.iterrows(), start=1):
            avg_month_q = round(float(dr["forecast_qty"]) / total_months, 2)
            dem_rows.append(
                [
                    f"Demand_{idx_d}",
                    str(dr["customer_or_region_id"]),
                    str(dr["sku_id"]),
                    "PeriodicDemand",
                    "First occurrence",
                    "Next day after interval",
                    "Order interval, days",
                    "Value",
                    "Value",
                    30.0,
                    "Quantity",
                    "Value",
                    "Value",
                    avg_month_q,
                    "(All periods)",
                    "Include",
                ]
            )
    _replace_sheet_rows(wb, "Demand", dem_rows)

    # 8. 更新 Experiments 参数
    if "Experiments" in wb.sheetnames:
        ws_exp = wb["Experiments"]
        for r_idx in range(2, ws_exp.max_row + 1):
            prop = ws_exp.cell(row=r_idx, column=2).value
            if prop == "Finances Unit":
                ws_exp.cell(row=r_idx, column=3).value = ccy
            elif prop == "Product Unit":
                ws_exp.cell(row=r_idx, column=3).value = "pcs"

    for extra_clear in (
        "Location Groups",
        "Location Groups Locations",
        "Period Groups",
        "Period Groups Periods",
        "Product Groups",
        "Product Groups Products",
    ):
        if extra_clear in wb.sheetnames:
            _replace_sheet_rows(wb, extra_clear, [])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    wb.close()
    _patch_ooxml_for_alx(out_path)
    return out_path
