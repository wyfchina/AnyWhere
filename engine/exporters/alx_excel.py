"""通用、案例无关的 anyLogistix 3.4.3 74-Sheet 工作簿导出器。

完全由 ``CaseBundle`` 动态驱动，支持任意节点规模、BOM/双源、多周期、
站点费用（``Facility Expenses``）、动态风险事件（13 列 ``Events``）、
CO2 系数与 ``Service Level`` / ``Available Inventory`` 扩展看板。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd

from engine.exporters._alx_common import (
    ALX_DATE_FORMAT,
    DEMAND_DETERMINISTIC_22_HEADERS,
    EVENTS_13_HEADERS,
    GATES_10_HEADERS,
    build_gate_specs,
    build_sourcing_rows_from_edges,
    build_time_window_specs,
    compute_lmo_stop_date,
    naive_dt,
    select_manufacturing_edges_for_factory_sku,
    to_export_ccy,
)
from engine.exporters.alx_inventory_policy import (
    ALX_POLICY_MIN_MAX_SAFETY_STOCK,
    ALX_POLICY_ON_DEMAND,
    ExportPairPolicy,
    resolve_alx_inventory_policies,
    sidecar_path_for,
    write_policy_sources,
)
from engine.scenario_loader import CaseBundle


def _replace_sheet_rows(
    wb: openpyxl.Workbook,
    sheet_name: str,
    rows: list[list[Any]],
    new_headers: list[str] | None = None,
) -> None:
    """保留第 1 行表头（或按需替换为精确结构表头），清空旧数据并写入新行。"""
    ws = wb[sheet_name]
    if ws.max_row > 0:
        ws.delete_rows(1, ws.max_row) if new_headers is not None else (
            ws.delete_rows(2, ws.max_row - 1) if ws.max_row > 1 else None
        )
    if new_headers is not None:
        ws.append(new_headers)
    for row in rows:
        ws.append(row)
        row_idx = ws.max_row
        for col_idx, val in enumerate(row, 1):
            if isinstance(val, datetime):
                ws.cell(row=row_idx, column=col_idx).number_format = ALX_DATE_FORMAT


def _patch_ooxml_for_alx(xlsx_path: Path) -> None:
    """补齐 openpyxl 保存时移除的 xl/sharedStrings.xml，规范关系相对路径并保留 Apache POI 标识。"""
    ct_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
    rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    app_ns = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
    ss_content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"
    ss_rel_type = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings"

    tmp_path = xlsx_path.with_suffix(".tmp.xlsx")
    with zipfile.ZipFile(xlsx_path, "r") as zin, zipfile.ZipFile(
        tmp_path, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        has_shared_strings = "xl/sharedStrings.xml" in zin.namelist()
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                ET.register_namespace("", ct_ns)
                root = ET.fromstring(data)
                exists = any(
                    el.attrib.get("PartName") == "/xl/sharedStrings.xml"
                    for el in root.findall(f"{{{ct_ns}}}Override")
                )
                if not exists:
                    ET.SubElement(
                        root,
                        f"{{{ct_ns}}}Override",
                        {"PartName": "/xl/sharedStrings.xml", "ContentType": ss_content_type},
                    )
                data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            elif item.filename == "xl/_rels/workbook.xml.rels":
                ET.register_namespace("", rel_ns)
                root = ET.fromstring(data)
                existing_ids: set[str] = set()
                has_ss_rel = False
                for rel in root.findall(f"{{{rel_ns}}}Relationship"):
                    rid = rel.attrib.get("Id", "")
                    if rid:
                        existing_ids.add(rid)
                    target = rel.attrib.get("Target", "")
                    if target.startswith("/xl/"):
                        rel.set("Target", target[len("/xl/") :])
                    if rel.attrib.get("Type") == ss_rel_type:
                        has_ss_rel = True
                if not has_ss_rel:
                    new_id = "rIdSharedStrings"
                    if new_id in existing_ids:
                        idx = 1
                        while f"rId{idx}" in existing_ids:
                            idx += 1
                        new_id = f"rId{idx}"
                    ET.SubElement(
                        root,
                        f"{{{rel_ns}}}Relationship",
                        {"Id": new_id, "Type": ss_rel_type, "Target": "sharedStrings.xml"},
                    )
                data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            elif item.filename == "docProps/app.xml":
                ET.register_namespace("", app_ns)
                root = ET.fromstring(data)
                app_el = root.find(f"{{{app_ns}}}Application")
                if app_el is not None:
                    app_el.text = "Apache POI"
                data = ET.tostring(root, encoding="utf-8", xml_declaration=True)

            zout.writestr(item, data)

        if not has_shared_strings:
            zout.writestr(
                "xl/sharedStrings.xml",
                b'<?xml version="1.0" encoding="UTF-8"?>\n'
                b'<sst count="0" uniqueCount="0" xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>',
            )

    tmp_path.replace(xlsx_path)


    # 使用 _alx_common.select_line_for_product 替代局部重复定义


def _append_dashboard_chart(
    ws_dash: openpyxl.worksheet.worksheet.Worksheet,
    page_name: str,
    chart_name: str,
    chart_id: str,
    stat_name: str,
    chart_type: str,
    detail_keys: list[str],
    row_pos: float,
    col_pos: float,
    width: float,
    height: float,
    accumulative: bool = True,
) -> None:
    base_rows = [
        ["Simulation", page_name, chart_name, chart_id, "accumulative", accumulative, None],
        ["Simulation", page_name, chart_name, chart_id, "chartType", chart_type, None],
    ]
    if detail_keys:
        for dk in detail_keys:
            base_rows.append(["Simulation", page_name, chart_name, chart_id, "detailKeys", dk, None])
    else:
        base_rows.append(["Simulation", page_name, chart_name, chart_id, "detailKeys", None, None])
    base_rows.extend(
        [
            ["Simulation", page_name, chart_name, chart_id, "layoutData", "Height", height],
            ["Simulation", page_name, chart_name, chart_id, "layoutData", "Start column", col_pos],
            ["Simulation", page_name, chart_name, chart_id, "layoutData", "Start row", row_pos],
            ["Simulation", page_name, chart_name, chart_id, "layoutData", "Width", width],
            ["Simulation", page_name, chart_name, chart_id, "statistics", stat_name, None],
        ]
    )
    for r in base_rows:
        ws_dash.append(r)


def export_case_to_alx_excel(
    bundle: CaseBundle,
    out_path: Path,
    template_path: Path | None = None,
    benchmark_strict: bool = False,
    benchmark_backorder_policy: str = "AllowedTotal",
    benchmark_ftl_min_load_ratio: float | None = None,
    benchmark_include_fleets: bool = False,
    benchmark_risk_replications: int | None = None,
    policy_config: dict[str, Any] | None = None,
) -> Path:
    """将通用 ``CaseBundle`` 导出为严格对齐 anyLogistix 3.4.3 74-Sheet 规范的工作簿。

    ``policy_config`` 为库存策略配置（形状同
    ``engine.storage.repository.load_inventory_policy_config``），为空时等价于「只有既有
    16 表基础行」。取值口径见 ``engine.exporters.alx_inventory_policy``：Min=再订货点、
    Max=目标上限、Safety stock=用户填的安全库存（**不再有 0.35 × s 推导**）；存在 ALX 无等价
    映射的组合（(R,Q) / DOS / 显式周期检查）时抛 ``AlxPolicyExportBlocked`` 且不写任何文件。
    每个导出行的取值级别与来源标记写入工作簿旁的 ``<名称>_policy_sources.csv``。
    """
    policy_view = resolve_alx_inventory_policies(bundle, policy_config)
    policy_view.raise_if_blocked()

    tpl = template_path or Path(bundle.manifest.alx_template_path)
    if not tpl.is_absolute():
        for base_dir in (bundle.case_dir.parent.parent, Path(__file__).resolve().parents[2]):
            candidate = base_dir / tpl
            if candidate.is_file():
                tpl = candidate
                break
    if not tpl.is_file():
        raise FileNotFoundError(f"缺少原生模板基准文件: {tpl}")

    wb = openpyxl.load_workbook(tpl, data_only=False)
    ccy = bundle.manifest.alx_export_currency
    horizon_start = naive_dt(bundle.manifest.horizon_start)
    assert horizon_start is not None
    horizon_end = horizon_start + timedelta(days=bundle.manifest.horizon_weeks * 7 - 1)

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
            ["Description", bundle.scenario_description or bundle.manifest.description or bundle.scenario_id],
            ["Name", bundle.scenario_id],
            ["Scenario Version", bundle.manifest.scenario_version],
            ["Type", bundle.manifest.scenario_type],
        ],
    )

    # 2. Icons（标准 4 类图标）
    _replace_sheet_rows(
        wb,
        "Icons",
        [
            [319.0, "DC", 222.0, 62.0, 38.0],
            [320.0, "FACTORY", 240.0, 134.0, 33.0],
            [321.0, "CUSTOMER", 75.0, 127.0, 255.0],
            [322.0, "SUPPLIER", 45.0, 203.0, 145.0],
        ],
    )

    # 3. Locations
    loc_rows: list[list[Any]] = []
    for _, s in sites_df.iterrows():
        sid = str(s["site_id"])
        loc_id = f"{sid}_LOC"
        city = str(s["city"]) if "city" in sites_df.columns and pd.notna(s["city"]) else str(s["site_name"])
        region = str(s["region"]) if "region" in sites_df.columns and pd.notna(s["region"]) else ""
        country = (
            str(s["country"])
            if "country" in sites_df.columns and pd.notna(s["country"])
            else bundle.manifest.default_country
        )
        loc_rows.append(
            [
                loc_id,
                sid,
                loc_id,
                city,
                region,
                country,
                None,
                float(s["latitude"]),
                float(s["longitude"]),
                False,
            ]
        )
    _replace_sheet_rows(wb, "Locations", loc_rows)

    # 4. Suppliers / Factories / Factories PPP / DCs / Customers
    sup_df = sites_df[sites_df["site_type"] == "SUPPLIER"]
    _replace_sheet_rows(
        wb,
        "Suppliers",
        [
            [str(s["site_id"]), str(s["site_id"]), "Supplier", f"{s['site_id']}_LOC", True, "Include", 322.0]
            for _, s in sup_df.iterrows()
        ],
    )

    fac_df = sites_df[sites_df["site_type"] == "FACTORY"]
    _replace_sheet_rows(
        wb,
        "Factories",
        [
            [
                str(s["site_id"]),
                str(s["site_id"]),
                "Factory",
                f"{s['site_id']}_LOC",
                True,
                "Include",
                "FIFO",
                "FREE_LINES_AND_UNCOMMITTED_MATERIALS",
                0.0,
                "pcs",
                "EQUAL",
                False,
                320.0,
            ]
            for _, s in fac_df.iterrows()
        ],
    )

    fam_order = sorted({str(x) for x in finished_df["product_family"].tolist()})
    fam_priority = {fam: float(idx + 1) for idx, fam in enumerate(fam_order)}
    ppp_rows: list[list[Any]] = []
    mfg_df = getattr(bundle, "manufacturing_edges", pd.DataFrame())
    qual_fac_skus: set[tuple[str, str]] = (
        {(str(mr["factory_id"]), str(mr["sku_id"])) for _, mr in mfg_df.iterrows()}
        if mfg_df is not None and not mfg_df.empty
        else set()
    )
    for _, f in fac_df.iterrows():
        fid = str(f["site_id"])
        for _, p in finished_df.iterrows():
            sku_p = str(p["sku_id"])
            if qual_fac_skus and (fid, sku_p) not in qual_fac_skus:
                continue
            ppp_rows.append([fid, sku_p, fam_priority.get(str(p["product_family"]), 1.0)])
    _replace_sheet_rows(wb, "Factories PPP", ppp_rows)

    dc_df = sites_df[sites_df["site_type"] == "DC"]
    _replace_sheet_rows(
        wb,
        "Distribution Centers",
        [
            [
                str(s["site_id"]),
                str(s["site_id"]),
                "DC",
                f"{s['site_id']}_LOC",
                True,
                "Include",
                0.0,
                "pcs",
                "EQUAL",
                False,
                319.0,
            ]
            for _, s in dc_df.iterrows()
        ],
    )

    cust_df = sites_df[sites_df["site_type"] == "CUSTOMER"]
    _replace_sheet_rows(
        wb,
        "Customers",
        [
            [str(s["site_id"]), str(s["site_id"]), "Customer", f"{s['site_id']}_LOC", "Include", 321.0]
            for _, s in cust_df.iterrows()
        ],
    )

    # 5. Products
    prod_rows: list[list[Any]] = []
    for _, p in products_df.iterrows():
        val_cny = float(p["unit_value"]) if pd.notna(p.get("unit_value")) else 100.0
        val_ccy = to_export_ccy(val_cny, bundle)
        if str(p["product_family"]) == "RAW_MAT":
            sell_ccy, cost_ccy = round(val_ccy * 1.15, 2), round(val_ccy, 2)
        else:
            sell_ccy, cost_ccy = round(val_ccy * 1.25, 2), round(val_ccy, 2)
        prod_rows.append([str(p["sku_id"]), str(p["sku_id"]), str(p["base_unit"]), sell_ccy, cost_ccy, ccy])
    _replace_sheet_rows(wb, "Products", prod_rows)

    # 6. BOM & BOM Components
    bom_df = bundle.bom
    if not bom_df.empty:
        bom_pairs = bom_df[["bom_id", "finished_sku_id"]].drop_duplicates()
        _replace_sheet_rows(
            wb,
            "BOM",
            [[str(r["bom_id"]), str(r["bom_id"]), str(r["finished_sku_id"]), 1.0] for _, r in bom_pairs.iterrows()],
        )
        _replace_sheet_rows(
            wb,
            "BOM Components",
            [
                [str(r["bom_id"]), str(r["component_sku_id"]), float(r["component_qty"])]
                for _, r in bom_df.iterrows()
            ],
        )
        bom_by_fg = dict(zip(bom_pairs["finished_sku_id"].astype(str), bom_pairs["bom_id"].astype(str)))
    else:
        _replace_sheet_rows(wb, "BOM", [])
        _replace_sheet_rows(wb, "BOM Components", [])
        bom_by_fg = {}

    # 7. Periods
    period_rows: list[list[Any]] = []
    for wk in range(1, bundle.manifest.horizon_weeks + 1):
        p_start = horizon_start + timedelta(days=(wk - 1) * 7)
        p_end = p_start + timedelta(days=6)
        pid = f"W{wk:02d}"
        coeff = float(bundle.period_demand_multipliers.get(pid, 1.0))
        period_rows.append([pid, pid, p_start, p_end, coeff])
    _replace_sheet_rows(wb, "Periods", period_rows)

    # 8. Production Lines / Production Changeovers / Production Lines Changeovers / Production
    lines_df = bundle.production_lines
    _replace_sheet_rows(
        wb,
        "Production Lines",
        [
            [str(r["line_id"]), str(r["line_id"]), str(r["factory_id"]), 1.0, "Include"]
            for _, r in lines_df.iterrows()
        ],
    )

    co_df = bundle.changeover_matrix
    co_excel_rows: list[list[Any]] = []
    plc_rows: list[list[Any]] = []
    sku_fam = {str(p["sku_id"]): str(p["product_family"]) for _, p in products_df.iterrows()}
    line_fams = {
        str(r["line_id"]): {x.strip() for x in str(r.get("supported_families", "")).split(";") if x.strip()}
        for _, r in lines_df.iterrows()
    }
    line_mfg_skus: dict[str, set[str]] = {}
    if mfg_df is not None and not mfg_df.empty:
        for _, mr in mfg_df.iterrows():
            line_mfg_skus.setdefault(str(mr["line_id"]), set()).add(str(mr["sku_id"]))
    co_idx = 0
    for _, r in co_df.iterrows():
        f_sku = str(r["from_sku_id"])
        t_sku = str(r["to_sku_id"])
        if f_sku == t_sku:
            continue
        co_idx += 1
        cid = f"CO_{co_idx:02d}_{f_sku}_TO_{t_sku}"
        if benchmark_strict:
            mode_h = max(0.001, round(float(r["changeover_minutes"]) / 60.0, 4))
            min_h = max(0.0005, round(mode_h * 0.999, 4))
            max_h = round(max(mode_h + 0.0001, mode_h * 1.001), 4)
        else:
            mode_h = round(float(r["changeover_minutes"]) / 60.0, 3)
            min_h = round(mode_h * 0.75, 3)
            max_h = round(mode_h * 1.35, 3)
        cost_ccy = round(to_export_ccy(float(r["changeover_cost_cny"]), bundle), 2)
        co_excel_rows.append(
            [
                cid,
                cid,
                f_sku,
                t_sku,
                "Triangular",
                "Min Max Mode",
                min_h,
                max_h,
                mode_h,
                "hour",
                cost_ccy,
                ccy,
                "Include",
            ]
        )
        for lid, fams in line_fams.items():
            if line_mfg_skus:
                skus_l = line_mfg_skus.get(lid, set())
                if f_sku in skus_l and t_sku in skus_l:
                    plc_rows.append([lid, cid])
            elif not fams or (sku_fam.get(f_sku) in fams and sku_fam.get(t_sku) in fams):
                plc_rows.append([lid, cid])
    _replace_sheet_rows(wb, "Production Changeovers", co_excel_rows)
    _replace_sheet_rows(wb, "Production Lines Changeovers", plc_rows)

    prod_rule_rows: list[list[Any]] = []
    prod_rule_idx = 0
    for _, fac in fac_df.iterrows():
        fid = str(fac["site_id"])
        for _, p in finished_df.iterrows():
            sku = str(p["sku_id"])
            fam = str(p["product_family"])
            m_edges = select_manufacturing_edges_for_factory_sku(fid, sku, bundle, fam)
            if m_edges.empty:
                continue
            lrow = m_edges.iloc[0]
            prod_rule_idx += 1
            mins_per_unit = round(60.0 / float(lrow["rate_units_per_hour"]), 3)
            cost_ccy = round(to_export_ccy(float(lrow["processing_cost_cny_per_unit"]), bundle), 2)
            bom_ref = str(lrow["bom_id"]) if lrow.get("bom_id") and pd.notna(lrow.get("bom_id")) else bom_by_fg.get(sku)
            prod_rule_rows.append(
                [
                    f"Production {prod_rule_idx}",
                    fid,
                    sku,
                    "ProductionTypeMake",
                    "Production time per unit",
                    "Value",
                    "Value",
                    mins_per_unit,
                    "Time unit",
                    "minute",
                    str(lrow["line_id"]),
                    "SINGLE_LINE",
                    bom_ref,
                    cost_ccy,
                    ccy,
                    0.0,
                    "(All periods)",
                    "Include",
                ]
            )
    _replace_sheet_rows(wb, "Production", prod_rule_rows)

    # 9. Inventory（口径见 engine/exporters/alx_inventory_policy.py）
    #    Min = 再订货点、Max = 目标上限、Safety stock = 用户填的安全库存（不再有 0.35 × s 推导）；
    #    无 ALX 等价映射的组合（(R,Q) / DOS / 显式周期检查）已在函数入口阻断。
    inv_df = bundle.inventory_policies
    inv_excel_rows: list[list[Any]] = []
    policy_source_rows: list[dict[str, Any]] = []
    inv_idx = 0
    min_split = 0.99 if benchmark_strict else 1.0
    exported_pairs: set[tuple[str, str]] = set()

    def _append_min_max_row(pair: ExportPairPolicy) -> None:
        nonlocal inv_idx
        inv_idx += 1
        row_id = f"Inventory {inv_idx}"
        inv_excel_rows.append(
            [
                row_id,
                pair.facility_id,
                pair.sku_id,
                ALX_POLICY_MIN_MAX_SAFETY_STOCK,
                "Max",
                float(pair.max_value),
                "Min",
                float(pair.min_value),
                "Safety stock",
                float(pair.safety_stock),
                float(pair.initial_on_hand),
                False,
                1.0,
                horizon_start,
                "Quantity",
                0.0,
                "day",
                min_split,
                "(All periods)",
                "Include",
            ]
        )
        policy_source_rows.append(pair.sidecar_row(row_id))

    def _append_on_demand_row(pair: ExportPairPolicy) -> None:
        nonlocal inv_idx
        inv_idx += 1
        row_id = f"Inventory {inv_idx}"
        inv_excel_rows.append(
            [
                row_id,
                pair.facility_id,
                pair.sku_id,
                ALX_POLICY_ON_DEMAND,
                None,
                None,
                None,
                None,
                None,
                None,
                float(pair.initial_on_hand),
                False,
                1.0,
                horizon_start,
                "Quantity",
                0.0,
                "day",
                min_split,
                "(All periods)",
                "Include",
            ]
        )
        policy_source_rows.append(pair.sidecar_row(row_id))

    # 9.1 既有 16 表基础行（顺序与旧导出一致）
    for _, r in inv_df.iterrows():
        key = (str(r["facility_id"]), str(r["sku_id"]))
        exported_pairs.add(key)
        _append_min_max_row(policy_view.pairs[key])

    # 9.2 工厂 × 成品：无基础行时沿用按需补货（Anylo 侧未配置，等价性未核对，见来源标注）
    for _, fac in fac_df.iterrows():
        fid = str(fac["site_id"])
        for _, p in finished_df.iterrows():
            key = (fid, str(p["sku_id"]))
            if key in exported_pairs:
                continue
            exported_pairs.add(key)
            pair = policy_view.pairs[key]
            if pair.alx_policy_type == ALX_POLICY_ON_DEMAND:
                _append_on_demand_row(pair)
            else:
                _append_min_max_row(pair)

    # 9.3 被策略配置激活、但不在既有覆盖范围内的组合（DC×原料、DC×成品无基础行等）
    for key, pair in policy_view.pairs.items():
        if key in exported_pairs or pair.alx_policy_type == ALX_POLICY_ON_DEMAND:
            continue
        exported_pairs.add(key)
        _append_min_max_row(pair)

    _replace_sheet_rows(wb, "Inventory", inv_excel_rows)

    # 10. Sourcing & Sourcing Sources（严格由图边表或兼容规则生成）
    src_rows: list[list[Any]] = []
    src_sources_rows: list[list[Any]] = []
    for idx, (dest_id, sku_id, stype, src_list) in enumerate(build_sourcing_rows_from_edges(bundle), 1):
        sid = f"Sourcing {idx}"
        src_rows.append([sid, dest_id, sku_id, stype, "(All periods)", "Include"])
        for src in src_list:
            src_sources_rows.append([sid, src])
    _replace_sheet_rows(wb, "Sourcing", src_rows)
    _replace_sheet_rows(wb, "Sourcing Sources", src_sources_rows)

    # 11. Vehicle Types & Paths（完全由 transport_lanes 动态生成）
    lanes_df = bundle.transport_lanes
    avg_upp = float(products_df["units_per_pallet"].mean()) if not products_df.empty else 30.0
    avg_wt_kg = (
        float(products_df["unit_weight_kg"].mean())
        if not products_df.empty and "unit_weight_kg" in products_df.columns
        else 1.0
    )
    vt_rows: list[list[Any]] = []
    path_rows: list[list[Any]] = []
    if not lanes_df.empty:
        for p_idx, (vtype, grp) in enumerate(lanes_df.groupby("vehicle_type", sort=False), 1):
            vname = str(vtype)
            avg_pal = float(grp["capacity_pallets"].mean()) if "capacity_pallets" in grp.columns else 16.0
            cap_pcs = max(50.0, round(avg_pal * avg_upp, 1))
            dists = grp["distance_km"].astype(float)
            trs = grp["transit_hours"].astype(float).clip(lower=0.25)
            speed_kmh = max(30.0, min(95.0, round(float((dists / trs).mean()), 1)))
            vt_rows.append([vname, vname, cap_pcs, "pcs", "Value", "Value", speed_kmh, "km/h"])

            if benchmark_strict:
                is_pure_per_kg = (
                    "rate_type" in grp.columns
                    and set(grp["rate_type"].astype(str).str.upper()) <= {"PER_KG_WITH_MIN"}
                    and float(grp["fixed_trip_cost_cny"].astype(float).abs().max()) < 1e-9
                    and float(grp["min_charge_cny"].astype(float).abs().max()) < 1e-9
                )
                if is_pure_per_kg and "rate_per_kg_cny" in grp.columns:
                    raw_cny_per_unit_km = float(
                        (grp["rate_per_kg_cny"].astype(float) * avg_wt_kg / dists.clip(lower=1.0)).mean()
                    )
                    cost_per_unit_km = max(0.0001, round(to_export_ccy(raw_cny_per_unit_km, bundle), 6))
                else:
                    avg_cost_cny = (
                        float(grp["fixed_trip_cost_cny"].mean()) / max(1.0, cap_pcs * max(1.0, float(dists.mean())))
                        + float(grp["rate_per_km_cny"].mean()) / max(1.0, cap_pcs)
                    )
                    cost_per_unit_km = max(0.0005, round(to_export_ccy(avg_cost_cny, bundle), 5))
            else:
                avg_cost_cny = (
                    float(grp["fixed_trip_cost_cny"].mean()) / max(1.0, cap_pcs * max(1.0, float(dists.mean())))
                    + float(grp["rate_per_km_cny"].mean()) / max(1.0, cap_pcs)
                )
                cost_per_unit_km = max(0.0005, round(to_export_ccy(avg_cost_cny, bundle), 5))
            co2_val = float(bundle.path_co2_per_unit.get(vname, 0.0))
            path_rows.append(
                [
                    f"Path {p_idx}",
                    "(All locations)",
                    "(All locations)",
                    "TransportationCostCalculatorVolumeDistance",
                    "CO2 per unit",
                    co2_val,
                    "Cost per unit",
                    cost_per_unit_km,
                    "Amount unit",
                    "pcs",
                    ccy,
                    0.0,
                    "km",
                    "Value",
                    "Value",
                    0.0,
                    "day",
                    bool(benchmark_strict),
                    vname,
                    "(All periods)",
                    f"{vname}_RATE",
                    "Include",
                ]
            )
    _replace_sheet_rows(wb, "Vehicle Types", vt_rows)
    _replace_sheet_rows(wb, "Paths", path_rows)

    # 12. Shipping & Shipping Destinations（按供应商聚合或起讫组动态生成）
    ship_rows: list[list[Any]] = []
    ship_dest_rows: list[list[Any]] = []
    site_type_map = dict(zip(sites_df["site_id"].astype(str), sites_df["site_type"].astype(str)))
    if not lanes_df.empty:
        sup_lanes = lanes_df[lanes_df["origin_site_id"].astype(str).map(site_type_map) == "SUPPLIER"]
        other_lanes = lanes_df[lanes_df["origin_site_id"].astype(str).map(site_type_map) != "SUPPLIER"]
        ship_idx = 0

        if not sup_lanes.empty:
            sup_groups = list(sup_lanes.groupby(["vehicle_type", "cutoff_time_hhmm"], sort=False))
            if len(sup_groups) == 1:
                for (vtype, cutoff), grp in sup_groups:
                    ship_idx += 1
                    sid = f"Shipping {ship_idx}"
                    end_t = f"{str(cutoff).strip()}:00" if len(str(cutoff).strip()) == 5 else "23:59:00"
                    ship_rows.append(
                        [
                            sid,
                            "(All suppliers)",
                            "(All products)",
                            str(vtype),
                            "ShippingPolicyLTL",
                            "Forbid partial delivery",
                            False,
                            "FIFO",
                            "00:00:00",
                            end_t,
                            "(All periods)",
                            "Include",
                        ]
                    )
                    for dest_id in sorted({str(x) for x in grp["dest_site_id"].tolist()}):
                        ship_dest_rows.append([sid, dest_id])
            else:
                for (orig_id, vtype, cutoff), grp in sup_lanes.groupby(
                    ["origin_site_id", "vehicle_type", "cutoff_time_hhmm"], sort=False
                ):
                    ship_idx += 1
                    sid = f"Shipping {ship_idx}"
                    end_t = f"{str(cutoff).strip()}:00" if len(str(cutoff).strip()) == 5 else "23:59:00"
                    ship_rows.append(
                        [
                            sid,
                            str(orig_id),
                            "(All products)",
                            str(vtype),
                            "ShippingPolicyLTL",
                            "Forbid partial delivery",
                            False,
                            "FIFO",
                            "00:00:00",
                            end_t,
                            "(All periods)",
                            "Include",
                        ]
                    )
                    for dest_id in sorted({str(x) for x in grp["dest_site_id"].tolist()}):
                        ship_dest_rows.append([sid, dest_id])

        if not other_lanes.empty:
            for (org, vtype, cutoff), grp in other_lanes.groupby(
                ["origin_site_id", "vehicle_type", "cutoff_time_hhmm"], sort=False
            ):
                ship_idx += 1
                sid = f"Shipping {ship_idx}"
                if benchmark_strict:
                    start_t = "00:00:00"
                    end_t = "23:59:00"
                else:
                    start_t = "06:00:00" if site_type_map.get(str(org)) == "FACTORY" else "07:00:00"
                    end_t = f"{str(cutoff).strip()}:00" if len(str(cutoff).strip()) == 5 else "19:00:00"
                tmodes = (
                    {str(x).upper() for x in grp["transport_mode"].tolist()}
                    if "transport_mode" in grp.columns
                    else set()
                )
                if benchmark_strict and benchmark_ftl_min_load_ratio is not None and "FTL" in tmodes:
                    ship_type = "ShippingPolicyFTL"
                    col1: Any = "Min load ratio"
                    col2: Any = float(benchmark_ftl_min_load_ratio)
                else:
                    ship_type = "ShippingPolicyLTL"
                    col1 = "Forbid partial delivery"
                    col2 = False
                ship_rows.append(
                    [
                        sid,
                        str(org),
                        "(All products)",
                        str(vtype),
                        ship_type,
                        col1,
                        col2,
                        "FIFO",
                        start_t,
                        end_t,
                        "(All periods)",
                        "Include",
                    ]
                )
                for dest_id in sorted({str(x) for x in grp["dest_site_id"].tolist()}):
                    ship_dest_rows.append([sid, dest_id])

    _replace_sheet_rows(wb, "Shipping", ship_rows)
    _replace_sheet_rows(wb, "Shipping Destinations", ship_dest_rows)

    # 12B. Fleets / Loading and Unloading Gates / Time Windows（原生 LMO 支持）
    fleet_rows: list[list[Any]] = []
    if (not benchmark_strict or benchmark_include_fleets) and not bundle.fleets.empty:
        for f_idx, (_, fr) in enumerate(bundle.fleets.iterrows(), 1):
            fleet_rows.append(
                [
                    f"Fleets {f_idx}",
                    str(fr["facility_id"]),
                    str(fr["vehicle_type"]),
                    float(fr["quantity"]),
                    round(to_export_ccy(float(fr.get("fixed_cost_cny", 0.0)), bundle), 2),
                    ccy,
                    str(fr.get("cost_time_unit") or "day"),
                ]
            )
    _replace_sheet_rows(wb, "Fleets", fleet_rows)

    gate_specs = build_gate_specs(bundle)
    gate_rows: list[list[Any]] = []
    gate_vt_rows: list[list[Any]] = []
    for gs in gate_specs:
        gate_rows.append(
            [
                gs.gate_id,
                gs.gate_id,
                gs.facility_id,
                gs.gate_type,
                float(gs.num_gates),
                gs.units,
                "Value",
                "Value",
                gs.processing_minutes,
                "minute",
            ]
        )
        for vt in gs.vehicle_types:
            gate_vt_rows.append([gs.gate_id, vt])
    _replace_sheet_rows(
        wb,
        "Loading and Unloading Gates",
        gate_rows,
        new_headers=GATES_10_HEADERS if gate_rows else None,
    )
    _replace_sheet_rows(wb, "Loading and Unloading Gates VT", gate_vt_rows)

    tw_specs = build_time_window_specs(bundle)
    tw_rows = [
        [tw.window_id, tw.facility_id, tw.operation, tw.start_time, tw.end_time, "(All periods)"]
        for tw in tw_specs
    ]
    _replace_sheet_rows(wb, "Time Windows", tw_rows)
    _replace_sheet_rows(wb, "Time Windows Days of Week", [])

    # 13. Demand
    dem_df = bundle.demand_orders
    prod_val_map = {
        str(p["sku_id"]): float(p["unit_value"]) if pd.notna(p.get("unit_value")) else 100.0
        for _, p in products_df.iterrows()
    }
    horizon_days = float(bundle.manifest.horizon_weeks * 7)
    demand_rows: list[list[Any]] = []
    if not dem_df.empty:
        grouped_dem = dem_df.groupby(["customer_id", "sku_id"], sort=False)
        for dem_idx, ((cid, sku), sub) in enumerate(grouped_dem, 1):
            rev_ccy = round(to_export_ccy(prod_val_map.get(str(sku), 100.0) * 1.25, bundle), 2)
            if benchmark_strict:
                sub_s = sub.copy()
                sub_s["_c_dt"] = pd.to_datetime(sub_s["order_created_at"])
                sub_s = sub_s.sort_values("_c_dt")
                if len(sub_s) > 1:
                    diffs_d = sub_s["_c_dt"].diff().dropna().dt.total_seconds() / 86400.0
                    interval_days = round(float(diffs_d.median()), 4)
                else:
                    interval_days = round(horizon_days, 4)
                qty_val = round(float(sub_s["order_qty"].mean()), 4)
                if "customer_due_at" in sub_s.columns and sub_s["customer_due_at"].notna().all():
                    elt_series = (
                        pd.to_datetime(sub_s["customer_due_at"]) - sub_s["_c_dt"]
                    ).dt.total_seconds() / 86400.0
                    elt_days = round(max(0.5, float(elt_series.mean())), 3)
                else:
                    elt_days = 3.0
                demand_rows.append(
                    [
                        f"Demand {dem_idx}",
                        str(cid),
                        str(sku),
                        "PeriodicDemand",
                        "First occurrence",
                        "First day",
                        "Order interval, days",
                        "Value",
                        "Value",
                        interval_days,
                        "Quantity",
                        "Value",
                        "Value",
                        qty_val,
                        "(All periods)",
                        rev_ccy,
                        ccy,
                        elt_days,
                        "day",
                        1.0,
                        benchmark_backorder_policy,
                        "Include",
                    ]
                )
            else:
                q_min = round(float(sub["order_qty"].min()), 1)
                q_max = round(float(sub["order_qty"].max()), 1)
                q_mode = round(float(sub["order_qty"].mean()), 1)
                if q_max <= q_min:
                    q_max = round(q_min + 1.0, 1)
                q_mode = min(max(q_mode, q_min), q_max)

                avg_int = max(2.0, round(horizon_days / max(1, len(sub)), 1))
                int_min = round(avg_int * 0.75, 1)
                int_max = round(avg_int * 1.25, 1)
                demand_rows.append(
                    [
                        f"Demand {dem_idx}",
                        str(cid),
                        str(sku),
                        "PeriodicDemand",
                        "First occurrence",
                        "Random time within interval",
                        "Order interval, days",
                        "Uniform",
                        "Min Max",
                        int_min,
                        int_max,
                        "Quantity",
                        "Triangular",
                        "Min Max Mode",
                        q_min,
                        q_max,
                        q_mode,
                        "(All periods)",
                        rev_ccy,
                        ccy,
                        3.0,
                        "day",
                        1.0,
                        "AllowedTotal",
                        "Include",
                    ]
                )
    if benchmark_strict:
        _replace_sheet_rows(wb, "Demand", demand_rows, new_headers=DEMAND_DETERMINISTIC_22_HEADERS)
    else:
        _replace_sheet_rows(wb, "Demand", demand_rows)

    # 14. Facility Expenses（8 列）
    exp_rows: list[list[Any]] = []
    if not bundle.facility_expenses.empty:
        for e_idx, (_, r) in enumerate(bundle.facility_expenses.iterrows(), 1):
            p_unit = r.get("product_unit")
            p_unit_clean = str(p_unit) if pd.notna(p_unit) and str(p_unit).strip() else None
            exp_rows.append(
                [
                    f"Facility Expense {e_idx}",
                    str(r["facility_id"]),
                    str(r["expense_type"]),
                    round(to_export_ccy(float(r["value_cny"]), bundle), 4),
                    ccy,
                    str(r.get("time_unit") or "day"),
                    p_unit_clean,
                    str(r.get("time_period") or "(All periods)"),
                ]
            )
    _replace_sheet_rows(wb, "Facility Expenses", exp_rows)

    # 15. Events（非空时切换为已核验的 SIM_Risk_Analysis 13 列结构）
    if not bundle.events.empty:
        ev_rows: list[list[Any]] = []
        for _, r in bundle.events.iterrows():
            etype = str(r["event_type"])
            otype = str(r.get("occurrence_type") or "Date")
            tkind = str(r["target_kind"])
            tobj = str(r["target_object"])
            trig = str(r["trigger"]) if pd.notna(r.get("trigger")) and str(r.get("trigger")).strip() else None
            prob = float(r["probability"]) if pd.notna(r.get("probability")) else 1.0

            if etype == "DemandCoefficient":
                c1: Any = "Coefficient"
                c2: Any = float(r["coefficient"]) if pd.notna(r.get("coefficient")) else 1.0
            else:
                c1 = "Changes state to"
                c2 = str(r["new_state"]) if pd.notna(r.get("new_state")) else "Temporarily closed"

            if otype == "Delay":
                occ_t: Any = "Value"
                c5: Any = "Value"
                c6: Any = float(r["delay_days"]) if pd.notna(r.get("delay_days")) else 1.0
            elif otype == "Random":
                occ_t = naive_dt(r.get("occurrence_at")) or horizon_start
                c5 = naive_dt(r.get("end_at")) or horizon_end
                c6 = None
            else:
                occ_t = naive_dt(r.get("occurrence_at")) or horizon_start
                c5 = None
                c6 = None

            ev_rows.append(
                [
                    str(r["event_id"]),
                    str(r["name"]),
                    etype,
                    c1,
                    c2,
                    tkind,
                    tobj,
                    otype,
                    occ_t,
                    c5,
                    c6,
                    trig,
                    prob,
                ]
            )
        _replace_sheet_rows(wb, "Events", ev_rows, new_headers=EVENTS_13_HEADERS)
    else:
        _replace_sheet_rows(wb, "Events", [])

    # 16. Experiments / Experiment Metrics / Experiment Dashboards（动态产线 + 下游服务水平/库存看板）
    ws_exp = wb["Experiments"]
    for row in ws_exp.iter_rows(min_row=2):
        exp_name = row[0].value
        prop_name = row[1].value
        if prop_name == "Finances Unit" and row[2].value == "EUR":
            row[2].value = ccy
        elif prop_name == "startDate":
            row[2].value = horizon_start
            row[2].number_format = ALX_DATE_FORMAT
        elif prop_name == "stopDate":
            row[2].value = (
                compute_lmo_stop_date(bundle, horizon_start, horizon_end)
                if exp_name == "Last mile optimization"
                else horizon_end
            )
            row[2].number_format = ALX_DATE_FORMAT
        elif exp_name == "Risk analysis" and benchmark_risk_replications is not None:
            if prop_name == "replicationsNumber":
                row[2].value = float(benchmark_risk_replications)
            elif prop_name == "failureServiceLevel":
                row[2].value = 0.96
            elif prop_name == "recoveryServiceLevel":
                row[2].value = 0.98
            elif prop_name == "targetStatName":
                row[2].value = "Service Level by Products"

    ws_met = wb["Experiment Metrics"]
    for row in ws_met.iter_rows(min_row=2):
        for cell in row:
            if cell.value == "i18n-Project-Unit-EUR":
                cell.value = f"i18n-Project-Unit-{ccy}"

    line_ids = [str(x) for x in lines_df["line_id"].tolist()] if not lines_df.empty else []
    primary_line_1 = line_ids[0] if len(line_ids) >= 1 else ""
    primary_line_2 = line_ids[1] if len(line_ids) >= 2 else primary_line_1

    ws_dash = wb["Experiment Dashboards"]
    chart_nums: list[int] = []
    for row in ws_dash.iter_rows(min_row=2):
        if row[3].value and isinstance(row[3].value, str):
            m = re.search(r"(\d+)$", row[3].value)
            if m:
                chart_nums.append(int(m.group(1)))
        for cell in row:
            if isinstance(cell.value, str):
                cell.value = (
                    cell.value.replace("First-step Lines", primary_line_1)
                    .replace("Last-step Lines", primary_line_2)
                )

    next_chart_num = (max(chart_nums) if chart_nums else 57) + 1
    existing_pages = {r[1].value for r in ws_dash.iter_rows(min_row=2) if r[0].value == "Simulation"}
    if "Service Level" not in existing_pages:
        _append_dashboard_chart(
            ws_dash,
            "Service Level",
            "ELT Service Level by Products",
            f"Chart {next_chart_num}",
            "ELT Service Level by Products",
            "LINE",
            ["PRODUCT"],
            0.0,
            0.0,
            3.0,
            1.0,
        )
        next_chart_num += 1
        _append_dashboard_chart(
            ws_dash,
            "Service Level",
            "Service Level by Orders",
            f"Chart {next_chart_num}",
            "Service Level by Orders",
            "LINE",
            ["SOURCE"],
            0.0,
            3.0,
            3.0,
            1.0,
        )
        next_chart_num += 1
        _append_dashboard_chart(
            ws_dash,
            "Service Level",
            "Mean Lead Time",
            f"Chart {next_chart_num}",
            "Mean Lead Time",
            "LINE",
            ["PRODUCT"],
            1.0,
            0.0,
            6.0,
            1.0,
        )
        next_chart_num += 1

    if "Available Inventory" not in existing_pages:
        _append_dashboard_chart(
            ws_dash,
            "Available Inventory",
            "Available Inventory",
            f"Chart {next_chart_num}",
            "Available Inventory",
            "LINE",
            ["OBJECT", "PRODUCT"],
            0.0,
            0.0,
            3.0,
            1.0,
        )
        next_chart_num += 1
        _append_dashboard_chart(
            ws_dash,
            "Available Inventory",
            "Available Inventory Including Backlog",
            f"Chart {next_chart_num}",
            "Available Inventory Including Backlog",
            "LINE",
            ["OBJECT", "PRODUCT"],
            0.0,
            3.0,
            3.0,
            1.0,
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    _patch_ooxml_for_alx(out_path)
    # 来源标注随工作簿旁路输出，不改动 ALX 工作簿结构（避免影响导入）
    write_policy_sources(sidecar_path_for(out_path), policy_source_rows)
    return out_path
