"""通用、案例无关的 anyLogistix 3.4.3 60-Sheet NO（网络优化）导出器。

以实测模板 ``主规划.xlsx`` 为基准底板，将 ``CaseBundle`` 与 18 个月 S&OP 契约包
（``SopDataPackage``）无损映射为标准 ALX Network Optimization 工作簿。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd

from engine.exporters._alx_common import (
    naive_dt,
    select_manufacturing_edges_for_factory_sku,
    to_export_ccy,
)
from engine.exporters.alx_excel import _patch_ooxml_for_alx, _replace_sheet_rows
from engine.scenario_loader import CaseBundle
from engine.sop.contracts import SopDataPackage, build_sop_data_package

ALX_BUILTIN_UNITS: set[str] = {
    "pcs",
    "kg",
    "g",
    "t",
    "lb",
    "m³",
    "m3",
    "l",
    "ft³",
    "km",
    "mile",
    "day",
    "hour",
    "min",
    "sec",
}


def _resolve_template(bundle: CaseBundle, template_path: Path | None, attr_name: str) -> Path:
    tpl = template_path or Path(getattr(bundle.manifest, attr_name))
    if not tpl.is_absolute():
        candidate = bundle.case_dir.parent.parent / tpl
        if candidate.is_file():
            tpl = candidate
    if not tpl.is_file():
        raise FileNotFoundError(f"缺少 ALX 原生模板基准文件: {tpl}")
    return tpl


def _clear_unused_no_sheets(wb: openpyxl.Workbook, names: list[str]) -> None:
    for sname in names:
        if sname in wb.sheetnames:
            _replace_sheet_rows(wb, sname, [])


def export_sop_to_alx_no_excel(
    bundle: CaseBundle,
    out_path: Path,
    sop_package: SopDataPackage | None = None,
    horizon_months: int = 18,
    demand_version: str = "CONSENSUS",
    template_path: Path | None = None,
) -> Path:
    """将 ``CaseBundle`` 与 18 个月 ``SopDataPackage`` 导出为 ALX 3.4.3 60-Sheet NO 工作簿。"""
    pkg = sop_package or build_sop_data_package(
        bundle,
        horizon_months=horizon_months,
        demand_version=demand_version,
    )
    tpl = _resolve_template(bundle, template_path, "alx_no_template_path")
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

    sku_unit = {str(r["sku_id"]): str(r["base_unit"]) for _, r in products_df.iterrows()}
    sku_val = {str(r["sku_id"]): float(r["unit_value"]) for _, r in products_df.iterrows()}
    sku_fam = {str(r["sku_id"]): str(r["product_family"]) for _, r in products_df.iterrows()}
    site_type = {str(r["site_id"]): str(r["site_type"]) for _, r in sites_df.iterrows()}
    site_coords = {
        str(r["site_id"]): (float(r["latitude"]), float(r["longitude"]))
        for _, r in sites_df.iterrows()
    }

    # 1. Scenario settings
    _replace_sheet_rows(
        wb,
        "Scenario settings",
        [
            ["Creation date", horizon_start],
            ["Description", f"{bundle.scenario_id} · 18M S&OP ({pkg.demand_version})"],
            ["Name", f"{bundle.scenario_id}_NO_18M"],
            ["Scenario Version", bundle.manifest.scenario_version],
            ["Type", "NO"],
        ],
    )

    # 2. Periods (M01..M18)
    period_rows: list[list[Any]] = []
    period_mid_dates: dict[str, datetime] = {}
    for m in months:
        s_dt = naive_dt(m.start_at)
        e_dt = naive_dt(m.end_at)
        assert s_dt is not None and e_dt is not None
        period_mid_dates[m.month_id] = datetime(s_dt.year, s_dt.month, min(15, m.days), 12, 0, 0)
        coef = float(bundle.period_demand_multipliers.get(m.period_id, 1.0))
        period_rows.append([m.period_id, m.period_id, s_dt, datetime(e_dt.year, e_dt.month, e_dt.day, 0, 0, 0), coef])
    _replace_sheet_rows(wb, "Periods", period_rows)

    # 3. Locations & 站点
    loc_rows: list[list[Any]] = []
    sup_rows: list[list[Any]] = []
    fac_rows: list[list[Any]] = []
    dc_rows: list[list[Any]] = []
    cust_rows: list[list[Any]] = []
    sup_ids: list[str] = []
    fac_ids: list[str] = []
    dc_ids: list[str] = []
    cust_ids: list[str] = []

    for _, r in sites_df.iterrows():
        sid = str(r["site_id"])
        stype = str(r["site_type"])
        loc_name = f"{sid}_loc"
        city = str(r.get("city") or sid)
        region = str(r.get("region") or "")
        country = str(r.get("country") or bundle.manifest.default_country)
        loc_rows.append([loc_name, "", loc_name, city, region, country, None, float(r["latitude"]), float(r["longitude"]), False])
        if stype == "SUPPLIER":
            sup_ids.append(sid)
            sup_rows.append([sid, sid, "Supplier", loc_name, True, "Include", 117.0])
        elif stype == "FACTORY":
            fac_ids.append(sid)
            fac_rows.append([sid, sid, "Factory", loc_name, True, "Include", 115.0])
        elif stype in ("DC", "CROSS_DOCK"):
            dc_ids.append(sid)
            dc_rows.append([sid, sid, "DC", loc_name, True, "Include", 114.0])
        elif stype == "CUSTOMER":
            cust_ids.append(sid)
            cust_rows.append([sid, sid, "Customer", loc_name, "Include", 116.0])

    _replace_sheet_rows(wb, "Locations", loc_rows)
    _replace_sheet_rows(wb, "Suppliers", sup_rows)
    _replace_sheet_rows(wb, "Factories", fac_rows)
    _replace_sheet_rows(wb, "Distribution Centers", dc_rows)
    _replace_sheet_rows(wb, "Customers", cust_rows)

    # 4. Groups（按模板层级建组供 Paths / Product Flows 复用）
    grp_rows = [
        ["Suppliers", "Suppliers", None],
        ["Factories", "Factories", None],
        ["DCs", "DCs", None],
        ["Customers", "Customers", None],
    ]
    _replace_sheet_rows(wb, "Groups", grp_rows)
    _replace_sheet_rows(wb, "Groups Suppliers", [["Suppliers", s] for s in sup_ids])
    _replace_sheet_rows(wb, "Groups Sites", [["Factories", f] for f in fac_ids] + [["DCs", d] for d in dc_ids])
    _replace_sheet_rows(wb, "Groups Customers", [["Customers", c] for c in cust_ids])

    # 5. Products, Units, Unit Conversions
    price_by_sku: dict[str, float] = {}
    if not pkg.monthly_demand_plan.empty:
        for sku_k, grp in pkg.monthly_demand_plan.groupby("sku_id"):
            price_by_sku[str(sku_k)] = float(grp["unit_selling_price_cny"].mean())

    prod_rows: list[list[Any]] = []
    unit_set: set[str] = {"pallet"}
    conv_rows: list[list[Any]] = []
    conv_idx = 1
    for _, pr in products_df.iterrows():
        sku = str(pr["sku_id"])
        u = str(pr["base_unit"])
        unit_set.add(u)
        sell_cny = price_by_sku.get(sku, float(pr["unit_value"]) * 1.45)
        cost_cny = float(pr["unit_value"])
        prod_rows.append([sku, str(pr["sku_name"]), u, round(to_export_ccy(sell_cny, bundle), 2), round(to_export_ccy(cost_cny, bundle), 2), ccy])
        conv_rows.append([f"Conv_{conv_idx}", sku, 1.0, float(pr["unit_weight_kg"]), "kg"])
        conv_idx += 1
        conv_rows.append([f"Conv_{conv_idx}", sku, 1.0, float(pr["unit_volume_m3"]), "m³"])
        conv_idx += 1
        conv_rows.append([f"Conv_{conv_idx}", sku, float(pr.get("units_per_pallet", 20.0) or 20.0), 1.0, "pallet"])
        conv_idx += 1

    _replace_sheet_rows(wb, "Products", prod_rows)
    custom_units = sorted(u for u in unit_set if u.strip().lower() not in ALX_BUILTIN_UNITS)
    _replace_sheet_rows(wb, "Units", [[u, u] for u in custom_units])
    _replace_sheet_rows(wb, "Unit Conversions", conv_rows)

    # 6. BOM & BOM Components
    bom_rows: list[list[Any]] = []
    bom_comp_rows: list[list[Any]] = []
    bom_by_fg: dict[str, str] = {}
    if not bundle.bom.empty:
        for bom_id, grp in bundle.bom.groupby("bom_id", sort=False):
            fg = str(grp["finished_sku_id"].iloc[0])
            bom_by_fg[fg] = str(bom_id)
            bom_rows.append([str(bom_id), str(bom_id), fg, 1.0])
            for _, br in grp.iterrows():
                bom_comp_rows.append([str(bom_id), str(br["component_sku_id"]), float(br["component_qty"])])
    _replace_sheet_rows(wb, "BOM", bom_rows)
    _replace_sheet_rows(wb, "BOM Components", bom_comp_rows)

    # 7. Sale Batch（供应商原料采购单价，按供应商×原料去重）
    sale_batch_rows: list[list[Any]] = []
    seen_batch: set[tuple[str, str]] = set()
    sup_src_df = bundle.supply_edges if not bundle.supply_edges.empty else bundle.supplier_catalog
    for _, sr in sup_src_df.iterrows():
        key_sr = (str(sr["supplier_id"]), str(sr["raw_sku_id"]))
        if key_sr in seen_batch:
            continue
        seen_batch.add(key_sr)
        sale_batch_rows.append(
            [
                f"Batch_{len(sale_batch_rows) + 1}",
                key_sr[0],
                key_sr[1],
                round(to_export_ccy(float(sr["unit_cost_cny"]), bundle), 2),
                ccy,
            ]
        )
    _replace_sheet_rows(wb, "Sale Batch", sale_batch_rows)

    # 8. Production（严格按 manufacturing_edges 为有资质的工厂×成品汇总兼容产线月度产能）
    shift_map: dict[str, Any] = {}
    for _, r in pkg.production_shift_tiers.iterrows():
        lid_k = str(r["line_id"])
        pid_k = str(r.get("period_id", "") or "").strip()
        if lid_k not in shift_map or pid_k in ("", "DEFAULT"):
            shift_map[lid_k] = r
    prod_cap_rows: list[list[Any]] = []
    p_idx = 1
    for fid in fac_ids:
        for _, fpr in finished_df.iterrows():
            fg = str(fpr["sku_id"])
            fam = sku_fam.get(fg, "")
            m_edges = select_manufacturing_edges_for_factory_sku(fid, fg, bundle, fam)
            if m_edges.empty:
                continue
            lrow = m_edges.iloc[0]
            lid = str(lrow["line_id"])
            sh = shift_map.get(lid, {})
            compat_hours = 0.0
            for _, fl in m_edges.iterrows():
                fl_sh = shift_map.get(str(fl["line_id"]), {})
                bs = float(fl_sh.get("base_shifts", 2))
                hs = float(fl_sh.get("hours_per_shift_month", 192.0))
                er = float(fl_sh.get("calibrated_effective_cap_ratio", 0.94))
                compat_hours += bs * hs * er
            rate = max(1.0, float(lrow["rate_units_per_hour"]))
            max_units_month = round(compat_hours * rate, 1)
            pcost = to_export_ccy(float(lrow["processing_cost_cny_per_unit"]), bundle)
            up_pen = to_export_ccy(float(sh.get("subcontract_premium_cny_per_unit", 30.0)), bundle)
            co2_val = float(bundle.path_co2_per_unit.get(fg, 0.0))
            bom_ref = str(lrow["bom_id"]) if lrow.get("bom_id") and pd.notna(lrow.get("bom_id")) else bom_by_fg.get(fg, "")
            prod_cap_rows.append(
                [
                    f"Prod_{p_idx}",
                    f"{fid}_{fg}",
                    fid,
                    fg,
                    bom_ref,
                    round(pcost, 3),
                    ccy,
                    0.0,
                    max_units_month,
                    False,
                    0.0,
                    0.0,
                    round(up_pen, 3),
                    co2_val,
                    "(All periods)",
                    "Include",
                ]
            )
            p_idx += 1
    _replace_sheet_rows(wb, "Production", prod_cap_rows)

    # 9. Product Storages（基础存储变量行 + 期初库存 + 整仓托盘峰值库容与外租罚金）
    storage_rows: list[list[Any]] = [
        [
            "StoBase_All",
            None,
            "(All sites)",
            True,
            "(All products)",
            True,
            0.0,
            0.0,
            0.0,
            0.0,
            False,
            0.0,
            0.0,
            0.0,
            0.0,
            ccy,
            None,
            "(All periods)",
            True,
            "Include",
        ]
    ]
    st_idx = 1
    first_mid = months[0].month_id
    for _, ir in bundle.inventory_policies.iterrows():
        fid = str(ir["facility_id"])
        sku = str(ir["sku_id"])
        init_q = float(ir["initial_on_hand"])
        ss = float(ir["safety_stock_s"])
        pen = to_export_ccy(float(ir["stockout_penalty_cny_per_unit"]), bundle)
        storage_rows.append(
            [
                f"StoInit_{st_idx}",
                None,
                fid,
                True,
                sku,
                True,
                round(init_q, 2),
                0.0,
                round(ss, 2),
                0.0,
                False,
                0.0,
                0.0,
                round(pen * 0.25, 2),
                0.0,
                ccy,
                sku_unit.get(sku, "pcs"),
                first_mid,
                True,
                "Include",
            ]
        )
        st_idx += 1

    for _, wr in pkg.warehouse_capacities.iterrows():
        wid = str(wr["site_id"])
        peak_f = max(1.0, float(wr["intra_month_peak_factor"]))
        own_eff_pal = round(float(wr["max_storage_pallets"]) / peak_f, 2)
        rent_pen = round(to_export_ccy(float(wr["overflow_rental_cost_cny_per_pallet_month"]), bundle), 3)
        storage_rows.append(
            [
                f"CapPal_{wid}",
                f"PalletCap_{wid}",
                wid,
                True,
                "(All products)",
                False,
                0.0,
                0.0,
                0.0,
                own_eff_pal,
                False,
                0.0,
                0.0,
                0.0,
                rent_pen,
                ccy,
                "pallet",
                "(All periods)",
                True,
                "Include",
            ]
        )
    _replace_sheet_rows(wb, "Product Storages", storage_rows)

    # 10. Vehicle Types, Paths, Product Flows & Product Flows Vehicle Types（长协/现货运力池+吞吐）
    vt_rows: list[list[Any]] = [
        ["ContractFleet", "ContractFleet", 20.0, "m³", "Value", "Value", 60.0, "km/h"],
        ["SpotFleet", "SpotFleet", 20.0, "m³", "Value", "Value", 60.0, "km/h"],
    ]
    _replace_sheet_rows(wb, "Vehicle Types", vt_rows)

    path_rows: list[list[Any]] = []
    # 末端 DC -> Customers 仍保留基础流；入厂与干线优先由稀疏图边决定（避免 100x12 笛卡尔爆炸）
    has_sparse_sup = not bundle.supply_edges.empty
    has_sparse_dist = not bundle.distribution_edges.empty
    flow_rows: list[list[Any]] = []
    if not has_sparse_sup:
        flow_rows.append(
            [
                "FlowBase_Sup_Fac",
                None,
                "Suppliers",
                True,
                "Factories",
                True,
                "(All products)",
                True,
                0.0,
                0.0,
                False,
                0.0,
                None,
                0.0,
                0.0,
                ccy,
                0.0,
                "km",
                0.0,
                "day",
                "(All periods)",
                True,
                "Include",
            ]
        )
    if not has_sparse_dist:
        flow_rows.append(
            [
                "FlowBase_Fac_DC",
                None,
                "Factories",
                True,
                "DCs",
                True,
                "(All products)",
                True,
                0.0,
                0.0,
                False,
                0.0,
                None,
                0.0,
                0.0,
                ccy,
                0.0,
                "km",
                0.0,
                "day",
                "(All periods)",
                True,
                "Include",
            ]
        )
    flow_rows.append(
        [
            "FlowBase_DC_Cust",
            None,
            "DCs",
            True,
            "Customers",
            True,
            "(All products)",
            True,
            0.0,
            0.0,
            False,
            0.0,
            None,
            0.0,
            0.0,
            ccy,
            0.0,
            "km",
            0.0,
            "day",
            "(All periods)",
            True,
            "Include",
        ]
    )
    flow_vt_rows: list[list[Any]] = []
    p_cnt = 1
    f_cnt = 1

    # 供应商 -> 工厂（稀疏有效通路：只写 supply_edges 存在的 (sup_id, fid)）
    seen_sup_fac: set[tuple[str, str]] = set()
    if has_sparse_sup:
        for _, sr in bundle.supply_edges.iterrows():
            sup_id = str(sr["supplier_id"])
            fid = str(sr["factory_id"])
            rm = str(sr["raw_sku_id"])
            if (sup_id, fid) not in seen_sup_fac:
                seen_sup_fac.add((sup_id, fid))
                path_rows.append(
                    [
                        f"Path_{p_cnt}",
                        f"{sup_id}_loc",
                        f"{fid}_loc",
                        "TransportationCostCalculatorVolumeDistance",
                        "CO2 per unit",
                        0.0,
                        "Cost per unit",
                        round(to_export_ccy(2.0, bundle), 4),
                        "Amount unit",
                        "m³",
                        ccy,
                        0.0,
                        "km",
                        "Value",
                        "Value",
                        1.0,
                        "day",
                        False,
                        "ContractFleet",
                        "LTL",
                        0.0,
                        "(All periods)",
                        "Include",
                    ]
                )
                p_cnt += 1
            raw_cap = sr.get("max_monthly_capacity_qty")
            max_tp = round(float(raw_cap), 2) if raw_cap is not None and pd.notna(raw_cap) else 0.0
            flow_rows.append(
                [
                    f"FlowSup_{f_cnt}",
                    None,
                    sup_id,
                    True,
                    fid,
                    True,
                    rm,
                    True,
                    0.0,
                    max_tp,
                    False,
                    0.0,
                    sku_unit.get(rm, "pcs"),
                    0.0,
                    0.0,
                    ccy,
                    0.0,
                    "km",
                    0.0,
                    "day",
                    "(All periods)",
                    True,
                    "Include",
                ]
            )
            f_cnt += 1
    else:
        for fid in fac_ids:
            for sup_id in sup_ids:
                path_rows.append(
                    [
                        f"Path_{p_cnt}",
                        f"{sup_id}_loc",
                        f"{fid}_loc",
                        "TransportationCostCalculatorVolumeDistance",
                        "CO2 per unit",
                        0.0,
                        "Cost per unit",
                        round(to_export_ccy(2.0, bundle), 4),
                        "Amount unit",
                        "m³",
                        ccy,
                        0.0,
                        "km",
                        "Value",
                        "Value",
                        1.0,
                        "day",
                        False,
                        "ContractFleet",
                        "LTL",
                        0.0,
                        "(All periods)",
                        "Include",
                    ]
                )
                p_cnt += 1

    # 工厂 -> DC 稀疏基础许可流（仅按 distribution_edges 声明的合法通路）
    if has_sparse_dist:
        seen_trunk_flow: set[tuple[str, str, str]] = set()
        for _, dr in bundle.distribution_edges.iterrows():
            orig = str(dr["origin_site_id"])
            dest = str(dr["dest_site_id"])
            if site_type.get(orig) != "FACTORY" or site_type.get(dest) not in ("DC", "CROSS_DOCK"):
                continue
            sku_d = str(dr["sku_id"])
            key_fd = (orig, dest, "(All products)" if sku_d == "*" else sku_d)
            if key_fd in seen_trunk_flow:
                continue
            seen_trunk_flow.add(key_fd)
            flow_rows.append(
                [
                    f"FlowTrunkBase_{f_cnt}",
                    None,
                    orig,
                    True,
                    dest,
                    True,
                    key_fd[2],
                    True,
                    0.0,
                    0.0,
                    False,
                    0.0,
                    None,
                    0.0,
                    0.0,
                    ccy,
                    0.0,
                    "km",
                    0.0,
                    "day",
                    "(All periods)",
                    True,
                    "Include",
                ]
            )
            f_cnt += 1

    # 预计算起讫点参考运距（km），使 VolumeDistance 单价按每托·公里写入
    lane_dist_lookup: dict[tuple[str, str], float] = {}
    if not bundle.transport_lanes.empty:
        for (o_k, d_k), grp in bundle.transport_lanes.groupby(["origin_site_id", "dest_site_id"]):
            lane_dist_lookup[(str(o_k), str(d_k))] = max(10.0, float(grp["distance_km"].astype(float).mean()))

    # S&OP 长协/现货运力池映射至 Paths + Product Flows
    for _, tr in pkg.transport_capacity_pools.iterrows():
        sc = str(tr["scope"])
        orig = str(tr["origin_site_id"])
        dest = str(tr["dest_site_or_region"])
        dest_ref = f"{dest}_loc" if dest != "*" and dest in site_coords else "Customers"
        dest_flow = dest if dest != "*" and dest in site_type else "Customers"
        # 单一目的地必须为 True；仅面向 Customers 组时设为 False 以按整组聚合约束月度运力池
        expand_dest = dest_flow != "Customers"
        if dest != "*" and (orig, dest) in lane_dist_lookup:
            ref_dist_km = lane_dist_lookup[(orig, dest)]
        else:
            orig_dists = [d for (o_k, _), d in lane_dist_lookup.items() if o_k == orig]
            ref_dist_km = sum(orig_dists) / len(orig_dists) if orig_dists else 150.0
        ref_dist_km = max(50.0, ref_dist_km)

        con_cost = round(to_export_ccy(float(tr["contract_cost_cny_per_pallet"]), bundle), 4)
        spot_cost = round(to_export_ccy(float(tr["spot_overflow_cost_cny_per_pallet"]), bundle), 4)
        con_rate_per_km = max(0.0005, round(con_cost / ref_dist_km, 5))
        spot_rate_per_km = max(0.0005, round(spot_cost / ref_dist_km, 5))
        con_cap = round(float(tr["contract_capacity_pallets_per_month"]) * float(tr["avg_pallet_utilization"]), 2)
        spot_cap = round(float(tr["spot_overflow_max_pallets_per_month"]) * float(tr["avg_pallet_utilization"]), 2)

        # 长协路径 & 流约束
        path_rows.append(
            [
                f"Path_{p_cnt}",
                f"{orig}_loc",
                dest_ref,
                "TransportationCostCalculatorVolumeDistance",
                "CO2 per unit",
                0.0,
                "Cost per unit",
                con_rate_per_km,
                "Amount unit",
                "pallet",
                ccy,
                0.0,
                "km",
                "Value",
                "Value",
                1.0,
                "day",
                False,
                "ContractFleet",
                "LTL",
                0.0,
                "(All periods)",
                "Include",
            ]
        )
        p_cnt += 1
        fid_con = f"Flow_{f_cnt}_{sc}_CON"
        flow_rows.append(
            [
                fid_con,
                None,
                orig,
                True,
                dest_flow,
                expand_dest,
                "(All products)",
                False,
                0.0,
                con_cap,
                False,
                0.0,
                "pallet",
                0.0,
                max(0.0, round(spot_cost - con_cost, 3)),
                ccy,
                0.0,
                "km",
                0.0,
                "day",
                "(All periods)",
                True,
                "Include",
            ]
        )
        flow_vt_rows.append([fid_con, "ContractFleet"])
        f_cnt += 1

        # 现货外协路径（若有上限）
        if spot_cap > 0:
            path_rows.append(
                [
                    f"Path_{p_cnt}",
                    f"{orig}_loc",
                    dest_ref,
                    "TransportationCostCalculatorVolumeDistance",
                    "CO2 per unit",
                    0.0,
                    "Cost per unit",
                    spot_rate_per_km,
                    "Amount unit",
                    "pallet",
                    ccy,
                    0.0,
                    "km",
                    "Value",
                    "Value",
                    1.0,
                    "day",
                    False,
                    "SpotFleet",
                    "LTL",
                    0.0,
                    "(All periods)",
                    "Include",
                ]
            )
            p_cnt += 1
            fid_spot = f"Flow_{f_cnt}_{sc}_SPOT"
            flow_rows.append(
                [
                    fid_spot,
                    None,
                    orig,
                    True,
                    dest_flow,
                    expand_dest,
                    "(All products)",
                    False,
                    0.0,
                    spot_cap,
                    False,
                    0.0,
                    "pallet",
                    0.0,
                    0.0,
                    ccy,
                    0.0,
                    "km",
                    0.0,
                    "day",
                    "(All periods)",
                    True,
                    "Include",
                ]
            )
            flow_vt_rows.append([fid_spot, "SpotFleet"])
            f_cnt += 1

    _replace_sheet_rows(wb, "Paths", path_rows)
    _replace_sheet_rows(wb, "Product Flows", flow_rows)
    _replace_sheet_rows(wb, "Product Flows Vehicle Types", flow_vt_rows)

    # 11. Facility Expenses & Processing Cost（持有成本、固定成本、入出库装卸费）
    exp_rows: list[list[Any]] = []
    e_idx = 1
    for _, fe in bundle.facility_expenses.iterrows():
        exp_rows.append(
            [
                f"Exp_{e_idx}",
                str(fe["facility_id"]),
                str(fe["expense_type"]),
                round(to_export_ccy(float(fe["value_cny"]), bundle), 4),
                ccy,
                str(fe.get("time_unit") or "day"),
                fe.get("product_unit") if str(fe.get("product_unit") or "") not in ("", "nan", "None") else None,
                str(fe.get("time_period") or "(All periods)"),
            ]
        )
        e_idx += 1
    avg_hold_day_cny = (sum(sku_val.values()) / max(1, len(sku_val))) * 0.18 / 365.0
    if not exp_rows:
        for wid in fac_ids + dc_ids:
            exp_rows.append(
                [f"Exp_{e_idx}", wid, "carryingCost", round(to_export_ccy(avg_hold_day_cny, bundle), 4), ccy, "day", "pcs", "(All periods)"]
            )
            e_idx += 1
    _replace_sheet_rows(wb, "Facility Expenses", exp_rows)

    proc_cost_rows: list[list[Any]] = []
    pc_idx = 1
    for _, wr in pkg.warehouse_capacities.iterrows():
        wid = str(wr["site_id"])
        proc_cost_rows.append(
            [
                f"Proc_{pc_idx}",
                wid,
                "(All products)",
                "InShipmProc",
                "pallet",
                round(to_export_ccy(float(wr["inbound_handling_cost_cny_per_pallet"]), bundle), 3),
                ccy,
                "(All periods)",
            ]
        )
        pc_idx += 1
        proc_cost_rows.append(
            [
                f"Proc_{pc_idx}",
                wid,
                "(All products)",
                "OutShipmProc",
                "pallet",
                round(to_export_ccy(float(wr["outbound_handling_cost_cny_per_pallet"]), bundle), 3),
                ccy,
                "(All periods)",
            ]
        )
        pc_idx += 1
    _replace_sheet_rows(wb, "Processing Cost", proc_cost_rows)

    # 12. Demand + Historic Demand（写入 18 个月月度滚动需求）
    dem_hdr_rows: list[list[Any]] = []
    hist_dem_rows: list[list[Any]] = []
    if not pkg.monthly_demand_plan.empty:
        grouped = pkg.monthly_demand_plan.groupby(["customer_or_region_id", "sku_id"], sort=True)
        for d_idx, ((cid, sku), grp) in enumerate(grouped, start=1):
            did = f"Demand_{d_idx}"
            avg_price = float(grp["unit_selling_price_cny"].mean())
            rev_ccy = round(to_export_ccy(avg_price, bundle), 3)
            down_pen = round(rev_ccy * 2.2, 3)
            dem_hdr_rows.append([did, str(cid), str(sku), "HistoricDemand", "(All periods)", rev_ccy, down_pen, 0.0, ccy, "Include"])
            for _, dr in grp.iterrows():
                mid = str(dr["period_id"])
                dt_val = period_mid_dates.get(mid, horizon_start)
                hist_dem_rows.append([did, dt_val, round(float(dr["forecast_qty"]), 2)])
    _replace_sheet_rows(wb, "Demand", dem_hdr_rows)
    _replace_sheet_rows(wb, "Historic Demand", hist_dem_rows)

    # 13. 更新 Experiments 中的周期与计量单位设置
    if "Experiments" in wb.sheetnames:
        ws_exp = wb["Experiments"]
        for r_idx in range(2, ws_exp.max_row + 1):
            prop = ws_exp.cell(row=r_idx, column=2).value
            if prop == "Finances Unit":
                ws_exp.cell(row=r_idx, column=3).value = ccy
            elif prop == "Product Unit":
                ws_exp.cell(row=r_idx, column=3).value = "pcs"
            elif prop == "startDate":
                ws_exp.cell(row=r_idx, column=3).value = horizon_start
            elif prop == "stopDate":
                ws_exp.cell(row=r_idx, column=3).value = horizon_end
            elif prop == "startPeriod" and ws_exp.cell(row=r_idx, column=3).value is not None:
                ws_exp.cell(row=r_idx, column=3).value = months[0].month_id
            elif prop == "endPeriod" and ws_exp.cell(row=r_idx, column=3).value is not None:
                ws_exp.cell(row=r_idx, column=3).value = months[-1].month_id

    # 14. 清理模板遗留旧业务数据表，避免干扰
    _clear_unused_no_sheets(
        wb,
        [
            "Assets Constraints",
            "CO2 from Facilities",
            "CO2 from Processing",
            "Custom Constraints",
            "Indicator Constraints",
            "Linear Expression Variables",
            "Linear Expressions",
            "Linear Ranges",
            "Linear Ranges Expressions",
            "Limiter Expressions",
            "Location Groups",
            "Location Groups Locations",
            "Period Groups",
            "Period Groups Periods",
            "Piecewise Functions",
            "Product Groups",
            "Product Groups Products",
            "Site States Changes",
            "Step Functions",
            "Tariffs",
        ],
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    wb.close()
    _patch_ooxml_for_alx(out_path)
    return out_path
